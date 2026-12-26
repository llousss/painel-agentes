"""Painel de agentes (Flask + Waitress), para a rede interna.

Uso:
  python app.py                 sobe o painel em http://127.0.0.1:8000 (HOST e PORT mudam)
  python demo.py                sobe a demonstração: dados fictícios, sem chave e sem rede

Usuários em usuarios.json (ver usuarios.py, que o painel do servidor também usa); mudanças valem na hora.
Admin (python usuarios.py admin <login>) vê a tela Uso, com o gasto do mês de todos, e gerencia os usuários por ela
(criar, editar, liberar agentes, dar admin, senha provisória, desativar, remover).

Cada pergunta roda numa thread: o navegador recebe o número do turno e pergunta o andamento a cada segundo
(GET /api/turnos/<id>), sem depender de streaming no Waitress.
"""
import csv
import hashlib
import io
import json
import logging
import os
import re
import secrets
import threading
import time
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

from flask import (Flask, Response, abort, jsonify, make_response, redirect, render_template, request, send_file,
                   session, url_for)
from flask.sessions import SecureCookieSessionInterface
from werkzeug.security import check_password_hash

import config_admin
import configuracao
import sessoes_ativas
import usuarios as cadastro

BASE_DIR = Path(__file__).resolve().parent
ARQUIVOS_ENV = configuracao.carregar(BASE_DIR)

import agente  # noqa: E402
import anexos  # noqa: E402
import analise  # noqa: E402
import bases  # noqa: E402
import pedidos as pedidos_texto  # noqa: E402
import planilha  # noqa: E402
import previa_planilha  # noqa: E402
import registro  # noqa: E402

PORTA_PADRAO = 8000
LIMITE_TABELA = 4 * 1024 * 1024  # a tabela que o "Baixar Excel" manda de volta
MAX_PERGUNTA = 2000
MAX_COMENTARIO = 500
MAX_FALHAS, BLOQUEIO = 5, timedelta(minutes=15)
SIMULTANEAS = int(os.environ.get('AGENTE_SIMULTANEAS') or 4)  # perguntas rodando ao mesmo tempo (API e banco)

log = logging.getLogger('painel')


def _chave_sessao():
    """SECRET_KEY do ambiente ou, se não houver, uma gerada uma vez e guardada em dados/ (fora do git)."""
    if os.environ.get('SECRET_KEY'):
        return os.environ['SECRET_KEY']
    caminho = BASE_DIR / 'dados' / 'chave_sessao'
    caminho.parent.mkdir(exist_ok=True)
    if not caminho.exists():
        caminho.write_text(secrets.token_hex(32), encoding='utf-8')
    return caminho.read_text(encoding='utf-8').strip()


class _SessaoSha512(SecureCookieSessionInterface):
    """Cookie de sessão assinado com HMAC-SHA512 (o padrão do Flask é SHA-1) e chave de 256 bits: assinatura
    simétrica, que computação quântica não quebra na prática. Trocar isto faz todo mundo entrar de novo uma vez."""
    digest_method = staticmethod(hashlib.sha512)


app = Flask(__name__)
app.session_interface = _SessaoSha512()
app.json.sort_keys = False
app.config.update(
    SECRET_KEY=_chave_sessao(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Strict',
    SESSION_COOKIE_NAME='painel_agentes',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    MAX_CONTENT_LENGTH=32 * 1024,  # limite geral; proteger() abre exceção para as rotas que recebem mais
)
SESSOES = sessoes_ativas.Sessoes()
sessoes_ativas.instalar(app, SESSOES)
registro.iniciar()

_falhas = {}
_falhas_lock = threading.Lock()
_andamento = {}                 # turno_id -> {'login', 'passo'}; some quando o turno termina
_ocupadas = set()               # conversas com uma pergunta rodando
_andamento_lock = threading.Lock()
_vagas = threading.BoundedSemaphore(SIMULTANEAS)


def credito_mensal():
    """Crédito de API do mês: o da tela (Configurações) > CREDITO_MENSAL_USD > padrão."""
    return config_admin.numero('credito_mensal_usd')[0]


def limite_usuario():
    """Limite padrão por pessoa: o da tela > LIMITE_MENSAL_USUARIO_USD > padrão."""
    return config_admin.numero('limite_mensal_usuario_usd')[0]


def limite_de(u):
    """Limite do mês da pessoa: o do cadastro (limite_mensal_usd) ou o padrão."""
    proprio = (u or {}).get('limite_mensal_usd')
    return float(proprio) if isinstance(proprio, (int, float)) and not isinstance(proprio, bool) else limite_usuario()


def usuarios():
    return {k: u for k, u in cadastro.todos().items() if u.get('ativo')}


def _marca_senha(u):
    return hashlib.sha256(u['senha_hash'].encode()).hexdigest()[:16]


def usuario_atual():
    return usuarios().get(session.get('usuario') or '')


# --- segurança ---
@app.url_defaults
def _versao_estatico(endpoint, valores):
    """?v=<data do arquivo> nos CSS/JS: depois de uma atualização o navegador não fica com a versão velha."""
    if endpoint == 'static' and 'filename' in valores:
        caminho = os.path.join(app.static_folder, valores['filename'])
        if os.path.isfile(caminho):
            valores['v'] = int(os.stat(caminho).st_mtime)


@app.after_request
def cabecalhos(resp):
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Referrer-Policy'] = 'no-referrer'
    resp.headers['X-Frame-Options'] = 'DENY'
    resp.headers['Content-Security-Policy'] = ("default-src 'self'; script-src 'self'; style-src 'self'; "
                                               "img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; "
                                               "base-uri 'none'")
    if request.path.startswith('/api/'):
        resp.headers['Cache-Control'] = 'no-store'
    return resp


def _csrf():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_urlsafe(32)
    return session['csrf']


app.jinja_env.globals['csrf_token'] = _csrf


@app.before_request
def proteger():
    if request.endpoint in ('login', 'static', sessoes_ativas.ENDPOINT):
        return None
    if request.endpoint == 'api_exportar_tabela':
        request.max_content_length = LIMITE_TABELA
    elif request.endpoint == 'api_avaliacao':  # "Resposta errada" com anexos (prints, PDF, planilhas)
        request.max_content_length = anexos.MAX_POR_RESPOSTA * anexos.LIMITE_ARQUIVO + 64 * 1024
    u = usuario_atual()
    # marca: muda com a senha; versao: muda quando o admin usa "Encerrar sessões" (a senha continua)
    if not u or session.get('marca') != _marca_senha(u) or session.get('versao', 0) != int(u.get('sessao_versao') or 0):
        session.clear()
        if request.path.startswith('/api/'):
            return jsonify(erro='Sessão expirada. Entre de novo.'), 401
        return redirect(url_for('login'))
    if request.method == 'POST':
        enviado = request.headers.get('X-CSRF-Token') or request.form.get('csrf')
        if not enviado or not secrets.compare_digest(enviado, session.get('csrf', '')):
            return jsonify(erro='Página expirada. Recarregue a página.'), 403
    SESSOES.marcar(session['usuario'], u.get('nome'))
    if u.get('trocar_senha') and request.endpoint not in ('alterar_senha', 'logout'):
        # senha provisória (dada pelo admin): nada além de criar a própria senha
        if request.path.startswith('/api/'):
            return jsonify(erro='Crie a sua senha em "Alterar senha" antes de continuar.'), 403
        return redirect(url_for('alterar_senha'))
    return None


def _tentativa(chave):
    """Conta uma tentativa de senha (antes de conferir). Devolve (bloqueado, até quando, falhas)."""
    with _falhas_lock:
        agora = datetime.now()
        falhas, ate, primeira = _falhas.get(chave, (0, None, agora))
        bloqueado = ate is not None and agora < ate
        if not bloqueado:
            if ate is not None or agora - primeira > BLOQUEIO:
                falhas, primeira = 0, agora
            falhas += 1
            _falhas[chave] = (0, agora + BLOQUEIO, agora) if falhas >= MAX_FALHAS else (falhas, None, primeira)
        return bloqueado, ate, falhas


@app.route('/login', methods=['GET', 'POST'])
def login():
    erro = None
    if request.method == 'POST':
        enviado = request.form.get('csrf', '')
        if not enviado or not secrets.compare_digest(enviado, session.get('csrf', '')):
            erro = 'Página expirada. Tente de novo.'
        else:
            ip = request.remote_addr or '?'
            bloqueado, ate, falhas = _tentativa(ip)
            login_ = request.form.get('usuario', '').strip().lower()
            u = usuarios().get(login_)
            senha = request.form.get('senha', '')
            if bloqueado:
                erro = f'Muitas tentativas. Tente de novo às {ate:%H:%M}.'
            elif u and check_password_hash(u['senha_hash'], senha):
                with _falhas_lock:
                    _falhas.pop(ip, None)
                if cadastro.precisa_refazer_hash(u['senha_hash']):
                    try:  # hash de custo antigo: refeito agora, com a senha que a pessoa acabou de digitar
                        cadastro.refazer_hash(login_, senha)
                        u = usuarios().get(login_) or u
                    except OSError:
                        log.exception('Não consegui refazer o hash da senha de %s', login_)
                session.clear()
                session.permanent = True
                session['usuario'] = login_
                session['marca'] = _marca_senha(u)
                session['versao'] = int(u.get('sessao_versao') or 0)
                _csrf()
                log.info('Login de %s (%s)', login_, ip)
                try:
                    registro.registrar_login(login_)
                except Exception:  # o último acesso é só informativo: não impede de entrar
                    log.exception('Não consegui gravar o último acesso de %s', login_)
                return redirect(url_for('alterar_senha' if u.get('trocar_senha') else 'index'))
            else:
                log.warning('Login recusado de %s (%d)', ip, falhas)
                time.sleep(1)
                erro = 'Usuário ou senha incorretos.'
    return render_template('login.html', erro=erro)


@app.post('/logout')
def logout():
    SESSOES.sair(session.get('usuario'))
    session.clear()
    return redirect(url_for('login'))


@app.route('/conta/senha', methods=['GET', 'POST'])
def alterar_senha():
    """A própria pessoa troca a senha. Confere a senha atual (com limite de tentativas por usuário); as outras
    sessões dela saem (a marca da sessão muda com o hash) e esta continua aberta."""
    u = usuario_atual()
    erro = ok = None
    if request.method == 'POST':
        login_ = session['usuario']
        atual = request.form.get('atual', '')
        nova = request.form.get('nova', '')
        bloqueado, ate, _ = _tentativa(f'senha:{login_}')
        if bloqueado:
            erro = f'Muitas tentativas. Tente de novo às {ate:%H:%M}.'
        elif not check_password_hash(u['senha_hash'], atual):
            log.warning('Troca de senha recusada para %s: senha atual errada', login_)
            time.sleep(1)
            erro = 'A senha atual não confere.'
        elif nova != request.form.get('confirma', ''):
            erro = 'A senha nova e a confirmação não são iguais.'
        elif nova == atual:
            erro = 'A senha nova precisa ser diferente da atual.'
        else:
            with _falhas_lock:
                _falhas.pop(f'senha:{login_}', None)
            try:
                cadastro.executar('senha', login_, senha=nova)
            except cadastro.Recusado as e:
                erro = str(e)
            else:
                u = usuario_atual()
                session['marca'] = _marca_senha(u)
                session['csrf'] = secrets.token_urlsafe(32)
                log.info('Senha trocada por %s', login_)
                ok = 'Senha alterada. Nas outras máquinas e abas, entre de novo com a senha nova.'
    return render_template('senha.html', usuario=u, erro=erro, ok=ok, minimo=cadastro.SENHA_MIN,
                           provisoria=bool(u.get('trocar_senha')))


# --- agentes por usuário ---
def _agente_permitido(nome):
    """O agente pelo nome, se o usuário logado pode usá-lo; senão 404 (não revela que o agente existe)."""
    for a in agente.permitidos(usuario_atual()):
        if a.nome == nome:
            return a
    abort(404)


@app.context_processor
def _menu_agentes():
    if not session.get('usuario'):
        return {'agentes_menu': [], 'bases_menu': None}
    u = usuario_atual()
    bases_menu = None
    if len(bases.configuradas()) > 1:
        liberadas, padrao = bases.da_pessoa(u)
        bases_menu = {'padrao': bases.exibir(padrao), 'outras': [bases.exibir(b) for b in liberadas if b != padrao]}
    return {'agentes_menu': agente.permitidos(u), 'bases_menu': bases_menu}


# --- páginas ---
@app.get('/')
def index():
    permitidos = agente.permitidos(usuario_atual())
    if not permitidos:
        return render_template('erro.html', codigo=403, usuario=usuario_atual(),
                               mensagem='Nenhum agente liberado para você. Fale com o TI.'), 403
    return redirect(url_for('pagina_agente', nome=permitidos[0].nome))


@app.get('/agente/<nome>')
def pagina_agente(nome):
    return render_template('chat.html', usuario=usuario_atual(), agente=_agente_permitido(nome),
                           rotulos=agente.rotulos())


@app.get('/uso')
def pagina_uso():
    if not usuario_atual().get('admin'):
        abort(403)
    return render_template('uso.html', usuario=usuario_atual())


# --- API ---
@app.get('/api/conversas')
def api_conversas():
    login_ = session['usuario']
    a = _agente_permitido(request.args.get('agente') or 'vendas')
    return jsonify(conversas=registro.conversas(login_, a.nome),
                   gasto_mes=round(registro.gasto_mes(login_), 4), limite=limite_de(usuario_atual()))


@app.get('/api/conversas/<int:conversa_id>')
def api_conversa(conversa_id):
    c = registro.conversa(conversa_id, session['usuario'])
    if not c:
        abort(404)
    _agente_permitido(c['agente'])
    turnos = registro.turnos(conversa_id)
    with _andamento_lock:
        for t in turnos:
            if t['id'] in _andamento:
                t['passo'] = _andamento[t['id']]['passo']
    return jsonify(conversa=c, turnos=turnos)


@app.post('/api/perguntar')
def api_perguntar():
    login_ = session['usuario']
    dados = request.get_json(silent=True) or {}
    pergunta = str(dados.get('pergunta') or '').strip()
    a = _agente_permitido(str(dados.get('agente') or 'vendas'))
    if not pergunta:
        return jsonify(erro='Escreva a pergunta.'), 400
    if len(pergunta) > MAX_PERGUNTA:
        return jsonify(erro=f'A pergunta passou de {MAX_PERGUNTA} caracteres.'), 400
    conversa_id = dados.get('conversa_id')
    if conversa_id is not None:
        c = registro.conversa(conversa_id, login_) if isinstance(conversa_id, int) else None
        if not c or c['agente'] != a.nome:
            return jsonify(erro='Conversa não encontrada.'), 404
    return _iniciar_turno(login_, a, pergunta, conversa_id)


def _iniciar_turno(login_, a, pergunta, conversa_id=None, titulo=None, bases_pessoa=None, antes_de_rodar=None):
    """Confere crédito e limite, abre o turno e roda a pergunta numa thread. conversa_id None = conversa nova.
    bases_pessoa: (liberadas, padrão) diferente do de quem pergunta (o "Testar de novo" usa a base de quem pediu).
    antes_de_rodar(turno_id): chamado antes da thread começar (ex.: marcar o turno como teste do pedido)."""
    if registro.gasto_mes() >= credito_mensal():
        return jsonify(erro='O crédito de API do mês acabou. Volta no dia 1º ou quando o TI liberar mais.'), 429
    if registro.gasto_mes(login_) >= limite_de(cadastro.todos().get(login_)):
        return jsonify(erro='Você chegou ao seu limite de uso deste mês. Fale com o TI se precisar de mais.'), 429
    with _andamento_lock:
        if any(x['login'] == login_ for x in _andamento.values()):
            return jsonify(erro='Espere a resposta anterior terminar.'), 409
    if conversa_id is None:
        conversa_id = registro.criar_conversa(login_, a.nome, titulo or ' '.join(pergunta.split())[:80])
    with _andamento_lock:
        # uma pergunta por pessoa por vez: os limites de gasto são conferidos antes, então em paralelo dariam para furar
        if conversa_id in _ocupadas or any(x['login'] == login_ for x in _andamento.values()):
            return jsonify(erro='Espere a resposta anterior terminar.'), 409
        _ocupadas.add(conversa_id)
        turno_id = registro.abrir_turno(conversa_id, login_, pergunta)
        _andamento[turno_id] = {'login': login_, 'passo': 'Na fila…'}
    if antes_de_rodar:
        antes_de_rodar(turno_id)
    threading.Thread(target=_rodar, args=(a, turno_id, conversa_id, login_, pergunta, bases_pessoa), daemon=True,
                     name=f'turno-{turno_id}').start()
    return jsonify(conversa_id=conversa_id, turno_id=turno_id, agente=a.nome), 202


@app.get('/api/turnos/<int:turno_id>')
def api_turno(turno_id):
    login_ = session['usuario']
    with _andamento_lock:
        rodando = _andamento.get(turno_id)
        if rodando:
            if rodando['login'] != login_:
                abort(404)
            return jsonify(status='andando', passo=rodando['passo'])
    for t in _turnos_do_usuario(turno_id, login_):
        return jsonify(id=t['id'], status=t['status'], resposta=t['resposta'], consultas=t['consultas'],
                       custo_usd=round(t['custo_usd'], 4), errada=t['errada'], comentario_erro=t['comentario_erro'],
                       anexos=t['anexos'])
    abort(404)


@app.post('/api/exportar/tabela')
def api_exportar_tabela():
    """Botão "Baixar Excel" de uma tabela da resposta: {titulo, cabecalho: [...], linhas: [[...]]} -> .xlsx.
    Só transforma o que já está na tela da pessoa (não consulta nada)."""
    dados = request.get_json(silent=True) or {}
    cabecalho, linhas = dados.get('cabecalho'), dados.get('linhas')
    if not isinstance(cabecalho, list) or not isinstance(linhas, list) or not all(isinstance(l, list) for l in linhas):
        abort(400)
    if not all(isinstance(v, (str, int, float)) or v is None for l in [cabecalho, *linhas] for v in l):
        abort(400)
    titulo = str(dados.get('titulo') or 'Tabela')[:60]
    try:
        conteudo = planilha.gerar(cabecalho, linhas, titulo)
    except ValueError as erro:
        return jsonify(erro=str(erro)), 400
    ascii_ = unicodedata.normalize('NFKD', titulo).encode('ascii', 'ignore').decode()
    nome = (re.sub(r'[^0-9A-Za-z]+', '-', ascii_.lower()).strip('-')[:50] or 'tabela') + datetime.now().strftime('-%Y%m%d-%H%M.xlsx')
    log.info('Tabela exportada para Excel por %s (%d linhas)', session['usuario'], len(linhas))
    return Response(conteudo, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': f'attachment; filename="{nome}"', 'Cache-Control': 'no-store'})


@app.post('/api/turnos/<int:turno_id>/avaliacao')
def api_avaliacao(turno_id):
    """Botão "resposta errada": {errada: true, comentario: "..."} marca; {errada: false} desfaz (e apaga os anexos).
    Também aceita multipart (errada, comentario e arquivos em "anexos"): os anexos somam aos que já estavam."""
    login_ = session['usuario']
    turno = next(iter(_turnos_do_usuario(turno_id, login_)), None)
    if not turno:
        abort(404)
    if turno['status'] == 'andando':
        return jsonify(erro='Espere a resposta terminar.'), 409
    if request.mimetype == 'multipart/form-data':
        dados = {'errada': request.form.get('errada') != 'false', 'comentario': request.form.get('comentario')}
        enviados = [a for a in request.files.getlist('anexos') if a and a.filename]
    else:
        dados, enviados = request.get_json(silent=True) or {}, []
    if dados.get('errada') is False:
        anexos.apagar(registro.desmarcar_errada(turno_id, login_))
        return jsonify(errada=False, anexos=[])
    ja_tinha = len(turno['anexos'])
    if ja_tinha + len(enviados) > anexos.MAX_POR_RESPOSTA:
        return _recusado(f'No máximo {anexos.MAX_POR_RESPOSTA} anexos por resposta'
                         + (f' (já tem {ja_tinha}).' if ja_tinha else '.'))
    try:
        lidos = [anexos.ler(a) for a in enviados]  # confere todos antes de gravar qualquer um
    except anexos.Recusado as erro:
        return _recusado(erro)
    comentario = ' '.join(str(dados.get('comentario') or '').split())[:MAX_COMENTARIO]
    registro.marcar_errada(turno_id, login_, comentario)
    for nome, conteudo in lidos:
        try:
            relativo = anexos.gravar(turno_id, nome, conteudo)
        except OSError:
            log.exception('Não consegui gravar o anexo %r do turno %s', nome, turno_id)
            return _recusado('A resposta foi marcada, mas não consegui guardar os anexos agora. Tente anexar de novo.', 500)
        registro.incluir_anexo(turno_id, login_, nome, len(conteudo), relativo)
    log.info('Turno %s marcado como errado por %s (%d anexo(s) novo(s))', turno_id, login_, len(lidos))
    return jsonify(errada=True, comentario_erro=comentario, anexos=registro.anexos_da_avaliacao(turno_id),
                   **registro.correcao_do_turno(turno_id))


def _anexo_visivel(anexo_id):
    """O anexo, se quem pede é o dono do turno ou admin (404 para os outros, sem dizer que existe)."""
    a = registro.anexo(anexo_id)
    if not a or (a['dono'] != session['usuario'] and not usuario_atual().get('admin')):
        abort(404)
    return a


@app.get('/api/anexos/<int:anexo_id>')
def api_anexo(anexo_id):
    """Abre o anexo: imagem e PDF no navegador, o resto baixa."""
    a = _anexo_visivel(anexo_id)
    caminho = anexos.caminho(a['arquivo'])
    if not caminho:
        abort(404)
    ext = anexos.extensao(a['nome'])
    mime = anexos.TIPOS.get(ext, ('application/octet-stream',))[0]
    return send_file(caminho, mimetype=mime, as_attachment=ext not in anexos.NO_NAVEGADOR, max_age=0,
                     download_name=a['nome'])


@app.get('/api/anexos/<int:anexo_id>/previa')
def api_anexo_previa(anexo_id):
    """Prévia de planilha anexada (.xlsx/.csv): as primeiras linhas de cada aba, para ver sem baixar."""
    a = _anexo_visivel(anexo_id)
    caminho = anexos.caminho(a['arquivo'])
    if not caminho:
        abort(404)
    try:
        previa = previa_planilha.gerar(a['nome'], caminho.read_bytes())
    except previa_planilha.SemPrevia as erro:
        return _recusado(erro, 422)
    except Exception:  # planilha malformada de um jeito não previsto: sem prévia, mas ainda dá para baixar
        log.exception('Prévia do anexo %s falhou', anexo_id)
        return _recusado('Não consegui montar a prévia dessa planilha. Baixe o arquivo para abrir no Excel.', 422)
    return jsonify(nome=a['nome'], max_linhas=previa_planilha.MAX_LINHAS, **previa)


@app.post('/api/anexos/<int:anexo_id>/remover')
def api_anexo_remover(anexo_id):
    """Quem marcou tira um anexo da resposta errada."""
    a = registro.anexo(anexo_id)
    if not a or a['dono'] != session['usuario']:
        abort(404)
    registro.remover_anexo(anexo_id)
    anexos.apagar([a['arquivo']])
    return jsonify(anexos=registro.anexos_da_avaliacao(a['turno_id']))


def _turnos_do_usuario(turno_id, login_):
    with registro.conexao() as conn:
        linha = conn.execute('SELECT conversa_id FROM turnos WHERE id = ? AND login = ?', (turno_id, login_)).fetchone()
    if not linha:
        return []
    return [t for t in registro.turnos(linha['conversa_id']) if t['id'] == turno_id]


def _passo(turno_id, texto):
    with _andamento_lock:
        if turno_id in _andamento:
            _andamento[turno_id]['passo'] = texto


def _rodar(agente_, turno_id, conversa_id, login_, pergunta, bases_pessoa=None):
    try:
        with _vagas:
            historico = registro.historico(conversa_id)
            status, resposta, consultas, novas = agente.responder(
                agente_, conversa_id, turno_id, login_, pergunta, historico,
                progresso=lambda texto: _passo(turno_id, texto),
                bases_pessoa=bases_pessoa or bases.da_pessoa(usuarios().get(login_)),
                agentes_pessoa=[x.titulo for x in agente.permitidos(usuarios().get(login_))])
        custo = registro.fechar_turno(turno_id, conversa_id, status, resposta, consultas, novas)
        log.info('Turno %s de %s: %s, US$ %.4f, %d consultas', turno_id, login_, status, custo, len(consultas))
    except agente.Indisponivel as erro:
        registro.fechar_turno(turno_id, conversa_id, 'erro', str(erro), [], [])
    except Exception:
        log.exception('Turno %s falhou', turno_id)
        registro.fechar_turno(turno_id, conversa_id, 'erro', 'Erro inesperado no painel. O TI foi avisado pelo log.', [], [])
    finally:
        with _andamento_lock:
            _andamento.pop(turno_id, None)
            _ocupadas.discard(conversa_id)


# logins que gastam sem ser uma pessoa (scripts): aparecem à parte na tela e ficam fora da previsão do mês
LOGINS_SISTEMA = {registro.LOGIN_COMPARACAO: 'Comparação de modelos'}


def _previsao(por_dia, gasto, credito):
    """Fim do mês no ritmo de uso das pessoas nos últimos 7 dias (ou desde o primeiro uso do mês, se mais recente).
    Scripts ficam fora do ritmo: uma rodada de comparação de modelos não se repete todo dia."""
    hoje = datetime.now().date()
    fim_mes = (hoje.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    dias_pessoas = {}
    for linha in por_dia:
        if linha['login'] not in LOGINS_SISTEMA:
            dias_pessoas[linha['dia']] = dias_pessoas.get(linha['dia'], 0) + linha['custo']
    inicio = hoje - timedelta(days=6)
    if dias_pessoas:
        inicio = max(inicio, datetime.strptime(min(dias_pessoas), '%Y-%m-%d').date())
    dias_base = (hoje - inicio).days + 1
    no_periodo = sum(v for d, v in dias_pessoas.items() if d >= inicio.isoformat())
    ritmo = no_periodo / dias_base if dias_pessoas else 0.0
    restantes = (fim_mes - hoje).days
    valor = gasto + ritmo * restantes
    esgota_em = None
    if gasto >= credito:
        esgota_em = hoje.isoformat()
    elif ritmo > 0 and valor > credito:
        esgota_em = (hoje + timedelta(days=int((credito - gasto) // ritmo) + 1)).isoformat()
    return {'valor': round(valor, 4), 'ritmo_dia': round(ritmo, 4), 'dias_base': dias_base,
            'dias_restantes': restantes, 'fim_mes': fim_mes.isoformat(),
            'renova_em': (fim_mes + timedelta(days=1)).isoformat(), 'esgota_em': esgota_em}


def _mes_pedido():
    """('AAAA-MM', início, fim) do ?mes= da URL (padrão: mês atual); 400 se o mês não vale."""
    try:
        return registro.periodo_mes(request.args.get('mes'))
    except ValueError as erro:
        abort(make_response(jsonify(erro=str(erro)), 400))


def _nomes():
    return {k: u.get('nome') for k, u in cadastro.todos().items()} | LOGINS_SISTEMA


@app.get('/api/uso')
def api_uso():
    _admin()
    mes, inicio, fim = _mes_pedido()
    atual = mes == datetime.now().strftime('%Y-%m')
    resumo = registro.resumo_mes(mes)
    saude, semana = analise.saude_consultas(inicio, fim)
    for c in resumo['consultas']:
        c.update(saude.get(c['ferramenta']) or {})
    nomes = _nomes()
    perguntas = [s for p in resumo['pedidos'] for s in p['perguntas']]
    for linha in resumo['por_usuario'] + perguntas + resumo['erradas']:
        linha['nome'] = nomes.get(linha['login']) or linha['login']
        linha['sistema'] = linha['login'] in LOGINS_SISTEMA
    todos_ = cadastro.todos()
    for linha in resumo['por_usuario']:
        linha['limite'] = limite_de(todos_.get(linha['login']))
    _acesso_de_quem_pediu(perguntas)
    gasto = sum(l['custo'] for l in resumo['por_usuario'])
    com_uso = {l['login'] for l in resumo['por_usuario']}
    sem_uso = sorted((u.get('nome') or k for k, u in usuarios().items() if k not in com_uso), key=str.casefold)
    ant_inicio, ant_fim, ant_inteiro = registro.periodo_anterior(mes)
    excluir = tuple(LOGINS_SISTEMA)
    return jsonify(resumo | {'rotulos': agente.rotulos(), 'sem_uso': sem_uso, 'mes_atual': atual,
                             'agentes': {n: x.titulo for n, x in agente.AGENTES.items()},
                             'bases': [{'nome': b, 'titulo': bases.exibir(b)} for b in bases.configuradas()],
                             'gasto_mes': round(gasto, 4), 'credito_mensal': credito_mensal(),
                             'previsao': _previsao(resumo['por_dia'], gasto, credito_mensal()) if atual else None,
                             'comparacao': {'atual': registro.totais(inicio, fim, excluir),
                                            'anterior': registro.totais(ant_inicio, ant_fim, excluir),
                                            'anterior_de': ant_inicio[:10], 'anterior_ate': ant_fim[:16],
                                            'anterior_inteiro': ant_inteiro},
                             'limite_usuario': limite_usuario(), 'modelo': agente.modelo(),
                             'esforco': agente.esforco(), 'precos': registro.PRECOS.get(agente.modelo()),
                             'semana_desde': semana, 'fator_lenta': analise.FATOR_LENTA, 'min_semana': analise.MIN_SEMANA,
                             'agora': registro.agora()})


# --- aba Análise (só admin) ---
MAX_GRUPO = 500


def _excluir_analise():
    """?scripts=1 põe os scripts (comparação de modelos) na análise; o padrão é só as pessoas."""
    return () if request.args.get('scripts') == '1' else tuple(LOGINS_SISTEMA)


@app.get('/api/uso/analise')
def api_uso_analise():
    """Mapa de calor, perguntas repetidas, eficiência por agente e por modelo e tempo de resposta do ?mes=."""
    _admin()
    mes, inicio, fim = _mes_pedido()
    excluir = _excluir_analise()
    nomes = _nomes()
    grupos = analise.repetidas(inicio, fim, excluir)
    for g in grupos:
        for e in g['exemplos']:
            e['nome'] = nomes.get(e['login']) or e['login']
    return jsonify(mes=mes, mes_atual=mes == datetime.now().strftime('%Y-%m'), scripts=not excluir,
                   agentes={n: x.titulo for n, x in agente.AGENTES.items()},
                   mapa_calor=analise.mapa_calor(inicio, fim, excluir), repetidas=grupos,
                   eficiencia={'agente': analise.eficiencia(inicio, fim, 'agente', excluir),
                               'modelo': analise.eficiencia(inicio, fim, 'modelo', excluir)},
                   duracao=analise.duracao_info(inicio, fim, excluir), agora=registro.agora())


@app.post('/api/uso/analise/pedido')
def api_uso_analise_pedido():
    """{membros: [chaves do grupo]}: as perguntas repetidas do ?mes= viram um pedido "atalho / relatório fixo"."""
    eu = _admin()['login']
    _, inicio, fim = _mes_pedido()
    membros = (request.get_json(silent=True) or {}).get('membros')
    if (not isinstance(membros, list) or not membros or len(membros) > analise.MAX_MEMBROS
            or any(not isinstance(m, str) or not m.strip() or len(m) > MAX_GRUPO for m in membros)):
        return _recusado('Grupo inválido.')
    criado = analise.pedido_de_repetidas(inicio, fim, membros, _excluir_analise())
    if not criado:
        return _recusado('Esse grupo não se repete mais neste mês. Atualize a análise.', 404)
    pedido_id, novo = criado
    if novo:
        log.info('Pedido %s (atalho) criado das perguntas repetidas por %s', pedido_id, eu)
        _acao('pedido_criar_atalho', f'pedido {pedido_id}', membros=membros)
    return jsonify(pedido=_pedido_completo(pedido_id), novo=novo), 201 if novo else 200


@app.get('/api/uso/consultas/<ferramenta>/erros')
def api_uso_consulta_erros(ferramenta):
    """Falhas mais recentes e chamadas mais lentas de uma consulta ao ERP no ?mes= (quando, quem, erro, parâmetros)."""
    _admin()
    _, inicio, fim = _mes_pedido()
    if len(ferramenta) > 100:
        abort(404)
    dados = analise.erros_consulta(ferramenta, inicio, fim)
    nomes = _nomes()
    for linha in dados['erros'] + dados['lentas']:
        linha['nome'] = nomes.get(linha['login']) or linha['login']
        linha['ok'] = bool(linha['ok'])
        try:
            linha['entrada'] = json.loads(linha['entrada'])
        except (TypeError, ValueError):
            pass
    return jsonify(ferramenta=ferramenta, **dados)


MAX_BUSCA = 200
PAGINA_PERGUNTAS = 15


def _filtro_perguntas():
    """Filtros de ?mes, pessoa ('' = pessoas, '*' = com os scripts, login = só ela), agente, base e q."""
    _, inicio, fim = _mes_pedido()
    pessoa = (request.args.get('pessoa') or '').strip()
    base = bases.normalizar(request.args.get('base'))
    return {'inicio': inicio, 'fim': fim,
            'login': pessoa if pessoa not in ('', '*') else None,
            'excluir': () if pessoa == '*' else tuple(LOGINS_SISTEMA),
            'agente': (request.args.get('agente') or '').strip() or None,
            'base': base if base in bases.configuradas() else None,
            'busca': (request.args.get('q') or '')[:MAX_BUSCA]}


@app.get('/api/uso/perguntas')
def api_uso_perguntas():
    """Perguntas do mês para a tabela "Perguntas do mês": filtradas e em páginas (?antes_de=<id da última linha>,
    ?limite até 100)."""
    _admin()
    try:
        antes_de = max(0, int(request.args.get('antes_de') or 0)) or None
        limite = min(100, max(1, int(request.args.get('limite') or PAGINA_PERGUNTAS)))
    except ValueError:
        return jsonify(erro='antes_de e limite são números.'), 400
    lista, total = registro.perguntas(**_filtro_perguntas(), antes_de=antes_de, limite=limite)
    nomes = _nomes()
    for t in lista:
        t['nome'] = nomes.get(t['login']) or t['login']
        t['sistema'] = t['login'] in LOGINS_SISTEMA
        t.pop('resposta', None)  # a lista não mostra a resposta: ela vem ao abrir o turno
    return jsonify(perguntas=lista, total=total)


@app.get('/api/uso/turno/<int:turno_id>')
def api_uso_turno(turno_id):
    """Um turno de qualquer pessoa, completo, para o admin abrir a partir da tela Uso e custos."""
    _admin()
    t = registro.turno_completo(turno_id)
    if not t:
        abort(404)
    t['nome'] = _nomes().get(t['login']) or t['login']
    t['sistema'] = t['login'] in LOGINS_SISTEMA
    return jsonify(turno=t)


# --- exportação CSV (Excel em português: separador ";" e BOM para os acentos) ---
TRECHO_RESPOSTA = 300
SITUACAO_TURNO = {'ok': 'Respondida', 'erro': 'Deu erro', 'recusado': 'Recusada', 'incompleto': 'Incompleta',
                  'andando': 'Rodando'}


def _celula(valor):
    """Texto que começa com = + - @ vira fórmula no Excel: um apóstrofo na frente deixa como texto."""
    if isinstance(valor, float):
        return f'{valor:.4f}'.replace('.', ',')
    if not isinstance(valor, str):
        return '' if valor is None else str(valor)
    texto = ' '.join(valor.split())  # quebras de linha e tabulações viram espaço: uma linha por registro
    return "'" + texto if texto[:1] in ('=', '+', '-', '@') else texto


def _csv(nome, cabecalho, linhas):
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=';', lineterminator='\r\n')
    escritor.writerow(cabecalho)
    escritor.writerows([_celula(v) for v in linha] for linha in linhas)
    return Response('\ufeff' + saida.getvalue(), content_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename="{nome}"', 'Cache-Control': 'no-store'})


@app.get('/api/uso/exportar/<tipo>.csv')
def api_uso_exportar(tipo):
    _admin()
    mes, inicio, fim = _mes_pedido()
    nomes = _nomes()
    rotulos = agente.rotulos()
    titulos = {n: x.titulo for n, x in agente.AGENTES.items()}
    if tipo == 'perguntas':
        lista, _ = registro.perguntas(**_filtro_perguntas(), limite=None)
        linhas = [(t['criado_em'], nomes.get(t['login']) or t['login'], t['login'], titulos.get(t['agente'], t['agente']),
                   t['pergunta'], (t['resposta'] or '')[:TRECHO_RESPOSTA], SITUACAO_TURNO.get(t['status'], t['status']),
                   'sim' if t['errada'] else '',
                   ', '.join(dict.fromkeys(rotulos.get(c['ferramenta'], c['ferramenta']) for c in t['consultas'])),
                   round(float(t['custo_usd'] or 0), 4)) for t in lista]
        cab = ('Quando', 'Pessoa', 'Login', 'Agente', 'Pergunta', f'Resposta (início, {TRECHO_RESPOSTA} caracteres)',
               'Situação', 'Marcada como errada', 'Consultas', 'Custo (US$)')
    elif tipo == 'pessoas':
        resumo = registro.resumo_mes(mes)
        linhas = [(nomes.get(u['login']) or u['login'], u['login'], 'script' if u['login'] in LOGINS_SISTEMA else 'pessoa',
                   u['perguntas'], round(u['custo'], 4), u['ultima']) for u in resumo['por_usuario']]
        cab = ('Pessoa', 'Login', 'Tipo', 'Perguntas', 'Gasto (US$)', 'Última pergunta')
    elif tipo == 'consultas':
        resumo = registro.resumo_mes(mes)
        saude, _ = analise.saude_consultas(inicio, fim)
        linhas = [(rotulos.get(c['ferramenta'], c['ferramenta']), c['ferramenta'], c['vezes'], c['erros'],
                   c['ms_medio'], (saude.get(c['ferramenta']) or {}).get('p95'),
                   (saude.get(c['ferramenta']) or {}).get('ms_semana'), c['ms_max']) for c in resumo['consultas']]
        cab = ('Consulta', 'Nome interno', 'Vezes', 'Falhas', 'Tempo médio (ms)', 'p95 (ms)',
               'Média dos últimos 7 dias (ms)', 'Mais lenta (ms)')
    else:
        abort(404)
    log.info('Exportação %s de %s por %s', tipo, mes, session['usuario'])
    _acao('exportar_csv', tipo, mes=mes, filtros={k: v for k, v in request.args.items() if k != 'mes'})
    return _csv(f'{tipo}-{mes}.csv', cab, linhas)


@app.post('/api/uso/errada/<int:turno_id>/conferida')
def api_conferir(turno_id):
    """O admin marca uma resposta errada como conferida ({conferida: false} desfaz)."""
    if not usuario_atual().get('admin'):
        abort(403)
    conferida = (request.get_json(silent=True) or {}).get('conferida') is not False
    if not registro.conferir_errada(turno_id, conferida):
        abort(404)
    _acao('resposta_conferir' if conferida else 'resposta_desconferir', f'turno {turno_id}')
    return jsonify(conferida=conferida)


@app.post('/api/uso/errada/<int:turno_id>/corrigir')
def api_corrigir(turno_id):
    """Manda a resposta errada para a fila de pedidos como correção (ou devolve a correção que já está aberta)."""
    eu = _admin()['login']
    pedido_id, criado = registro.abrir_correcao(turno_id)
    if not pedido_id:
        abort(404)
    if criado:
        log.info('Correção aberta para a resposta errada do turno %s por %s (pedido %s)', turno_id, eu, pedido_id)
        _acao('resposta_corrigir', f'turno {turno_id}', pedido=pedido_id)
    return jsonify(pedido=_pedido_completo(pedido_id), criado=criado)


# --- fila "Consultas que faltaram" (só admin) e aviso para quem perguntou ---
def _acesso_de_quem_pediu(perguntas):
    """Em cada pergunta da fila: os agentes que a pessoa usa hoje e se ela ainda está no cadastro."""
    todos = cadastro.todos()
    for s in perguntas:
        u = todos.get(s['login'])
        pode = {a.nome for a in agente.permitidos(u)} if u and u.get('ativo') else set()
        s['acesso'] = {n: n in pode for n in agente.AGENTES}
        s['no_cadastro'] = bool(u and u.get('ativo'))


def _pedido_ou_404(pedido_id):
    p = registro.pedido(pedido_id)
    if not p:
        abort(404)
    return p


def _pedido_completo(pedido_id):
    p = _pedido_ou_404(pedido_id)
    nomes = {k: u.get('nome') for k, u in cadastro.todos().items()} | LOGINS_SISTEMA
    for s in p['perguntas']:
        s['nome'] = nomes.get(s['login']) or s['login']
        s['sistema'] = s['login'] in LOGINS_SISTEMA
    _acesso_de_quem_pediu(p['perguntas'])
    return p


@app.post('/api/pedidos/<int:pedido_id>')
def api_pedido_alterar(pedido_id):
    """{situacao?, tipo?, nota?, agente_resposta?}: triagem do pedido."""
    _admin()
    _pedido_ou_404(pedido_id)
    dados = request.get_json(silent=True) or {}
    situacao, tipo, nota, resposta = (dados.get(k) for k in ('situacao', 'tipo', 'nota', 'agente_resposta'))
    if situacao is not None and situacao not in registro.SITUACOES:
        return _recusado('Situação inválida.')
    if tipo is not None and tipo not in registro.TIPOS:
        return _recusado('Tipo inválido.')
    if nota is not None and not isinstance(nota, str):
        return _recusado('Anotação inválida.')
    if resposta is not None and resposta != '' and resposta not in agente.AGENTES:
        return _recusado('Agente inválido.')
    if all(v is None for v in (situacao, tipo, nota, resposta)):
        return _recusado('Nada para alterar.')
    registro.alterar_pedido(pedido_id, situacao, tipo, None if nota is None else ' '.join(nota.split()), resposta)
    log.info('Pedido %s alterado por %s: %s', pedido_id, session['usuario'],
             ', '.join(k for k in ('situacao', 'tipo', 'nota', 'agente_resposta') if dados.get(k) is not None))
    _acao('pedido_alterar', f'pedido {pedido_id}', **{k: dados[k] for k in ('situacao', 'tipo', 'nota', 'agente_resposta')
                                                       if dados.get(k) is not None})
    return jsonify(pedido=_pedido_completo(pedido_id))


@app.post('/api/pedidos/<int:pedido_id>/juntar')
def api_pedido_juntar(pedido_id):
    """{destino: id}: as perguntas deste pedido passam para o destino (o mesmo pedido feito de outro jeito)."""
    _admin()
    destino = (request.get_json(silent=True) or {}).get('destino')
    if not isinstance(destino, int) or destino == pedido_id:
        return _recusado('Escolha outro pedido para juntar.')
    if not registro.juntar_pedidos(pedido_id, destino):
        abort(404)
    log.info('Pedido %s juntado ao %s por %s', pedido_id, destino, session['usuario'])
    _acao('pedido_juntar', f'pedido {pedido_id}', destino=destino)
    return jsonify(pedido=_pedido_completo(destino))


@app.get('/api/pedidos/<int:pedido_id>/texto')
def api_pedido_texto(pedido_id):
    """O pedido pronto para colar numa sessão do Claude Code."""
    _admin()
    p = _pedido_completo(pedido_id)
    usuarios_ = cadastro.todos()
    for s in p['perguntas']:
        s['base'] = bases.exibir(bases.da_pessoa(usuarios_.get(s['login']))[1])
        # correção: o caminho dos anexos no disco, para a sessão do Claude Code abrir o print ou a planilha
        arquivos = {a['id']: a['arquivo'] for a in registro.anexos_com_arquivo(s['turno_id'])} if s['turno_id'] else {}
        for a in s.get('anexos') or []:
            local = anexos.caminho(arquivos.get(a['id'], ''))
            a['caminho'] = str(local) if local else None
    return jsonify(texto=pedidos_texto.para_claude_code(p, agente.AGENTES, agente.rotulos()))


@app.post('/api/pedidos/<int:pedido_id>/testar')
def api_pedido_testar(pedido_id):
    """Roda de novo uma pergunta do pedido ({sugestao_id?}, padrão a mais recente) como o admin, no agente que
    responde e na base padrão de quem perguntou. O resultado fica no pedido (e na conversa do admin)."""
    eu = _admin()
    p = _pedido_ou_404(pedido_id)
    if not p['perguntas']:
        return _recusado('Este pedido não tem pergunta para testar.')
    escolhida = (request.get_json(silent=True) or {}).get('sugestao_id')
    s = next((x for x in p['perguntas'] if x['id'] == escolhida), p['perguntas'][-1])
    nome = p['agente_resposta'] or s['agente']
    a = next((x for x in agente.permitidos(eu) if x.nome == nome), None)
    if not a:
        return _recusado(f'Você não usa o agente {agente.AGENTES[nome].titulo if nome in agente.AGENTES else nome}.', 403)
    liberadas, padrao = bases.da_pessoa(eu)
    padrao_pessoa = bases.da_pessoa(cadastro.todos().get(s['login']))[1]
    bases_teste = (liberadas, padrao_pessoa if padrao_pessoa in liberadas else padrao)
    log.info('Pedido %s testado de novo por %s', pedido_id, eu['login'])
    _acao('pedido_testar', f'pedido {pedido_id}', agente=a.nome)
    return _iniciar_turno(eu['login'], a, s['pergunta'], titulo=f'Teste do pedido {pedido_id}: {s["pergunta"]}',
                          bases_pessoa=bases_teste, antes_de_rodar=lambda t: registro.marcar_teste(pedido_id, t))


@app.post('/api/pedidos/<int:pedido_id>/liberar')
def api_pedido_liberar(pedido_id):
    """{login, agente}: libera o agente para quem perguntou (pedido de "acesso a outro agente"). Quando todos os
    que perguntaram passam a usar o agente, o pedido fica resolvido e eles recebem o aviso."""
    eu = _admin()['login']
    p = _pedido_ou_404(pedido_id)
    dados = request.get_json(silent=True) or {}
    login_, nome = dados.get('login'), dados.get('agente')
    if nome not in agente.AGENTES:
        return _recusado('Agente inválido.')
    if login_ not in {s['login'] for s in p['perguntas']}:
        return _recusado('Essa pessoa não está neste pedido.')
    if not usuarios().get(login_):
        return _recusado('Essa pessoa não está ativa no cadastro.')
    try:
        cadastro.aplicar(login_, [('agentes', lambda u: _texto_agentes(u, {nome: True}))])
    except cadastro.Recusado as e:
        return _recusado(e)
    log.info('Agente %s liberado para %s por %s (pedido %s)', nome, login_, eu, pedido_id)
    _acao('agente_liberar', login_, agente=nome, pedido=pedido_id)
    pessoas = {s['login'] for s in p['perguntas'] if s['login'] not in LOGINS_SISTEMA and usuarios().get(s['login'])}
    todos_com_acesso = all(any(a.nome == nome for a in agente.permitidos(usuarios().get(x))) for x in pessoas)
    registro.alterar_pedido(pedido_id, situacao='resolvido' if todos_com_acesso else None, tipo='acesso',
                            agente_resposta=nome)
    return jsonify(pedido=_pedido_completo(pedido_id))


@app.get('/api/avisos')
def api_avisos():
    """Perguntas da pessoa que agora têm resposta (pedido resolvido), nos agentes que ela usa."""
    pode = {a.nome: a.titulo for a in agente.permitidos(usuario_atual())}
    return jsonify(avisos=[x | {'titulo_agente': pode[x['agente']]}
                           for x in registro.avisos(session['usuario']) if x['agente'] in pode])


@app.post('/api/avisos/<int:sugestao_id>/visto')
def api_aviso_visto(sugestao_id):
    if not registro.aviso_visto(sugestao_id, session['usuario']):
        abort(404)
    return jsonify(visto=True)


# --- gestão de usuários (só admin, na tela Uso e custos) ---
def _acao(acao, alvo='', **detalhes):
    """Uma linha no histórico de ações dos admins (quem = o admin logado). Nunca derruba a ação que já foi feita."""
    try:
        registro.registrar_acao(session.get('usuario'), acao, alvo, {k: v for k, v in detalhes.items() if v is not None})
    except Exception:  # noqa: BLE001 - o histórico não pode desfazer uma ação já gravada no cadastro
        log.exception('Falha ao gravar no histórico a ação %s (%s)', acao, alvo)


def _admin():
    """O admin logado; 403 para os outros."""
    u = usuario_atual()
    if not u.get('admin'):
        abort(403)
    return u


def _lista_usuarios():
    gasto = registro.gasto_mes_por_usuario()
    acessos = registro.ultimos_acessos()
    online = {s['login'] for s in SESSOES.listar()}
    lista = []
    for u in cadastro.publicos():
        pode = {a.nome for a in agente.permitidos(u)}
        liberadas, padrao = bases.da_pessoa(u)
        g = gasto.get(u['login']) or {'perguntas': 0, 'custo': 0.0}
        lista.append({k: u[k] for k in ('login', 'nome', 'ativo', 'admin', 'trocar_senha', 'criado_em')}
                     | {'acesso': {n: n in pode for n in agente.AGENTES}, 'perguntas': g['perguntas'],
                        'limite': limite_de(u), 'limite_proprio': u.get('limite_mensal_usd'),
                        'liberados': u['agentes'], 'tirados': u['sem_agentes'], 'bases_extras': u['bases'],
                        'base_cadastro': u['base'],
                        'bases': {b: b in liberadas for b in bases.configuradas()}, 'base': padrao,
                        'custo': round(g['custo'], 4), 'online': u['login'] in online,
                        'ultimo_acesso': acessos.get(u['login'])})
    return lista


def _resposta_usuarios(status=200, **extra):
    return jsonify(usuarios=_lista_usuarios(), eu=session['usuario'], senha_min=cadastro.SENHA_MIN,
                   limite_usuario=limite_usuario(),
                   agentes=[{'nome': a.nome, 'titulo': a.titulo, 'restrito': a.restrito} for a in agente.AGENTES.values()],
                   bases=[{'nome': b, 'titulo': bases.exibir(b), 'todos': b == bases.principal()}
                          for b in bases.configuradas()],
                   **extra), status


def _acesso_pedido(dados):
    """{agente: bool} do pedido, só com agentes que existem; None se não veio."""
    acesso = dados.get('acesso')
    if acesso is None:
        return None
    if not isinstance(acesso, dict) or any(k not in agente.AGENTES or not isinstance(v, bool) for k, v in acesso.items()):
        raise cadastro.Recusado('Lista de agentes inválida.')
    return acesso


def _passos_bases(dados):
    """Passos do cadastro para {bases: {MATRIZ: true, NORTE: false...}, base: 'NORTE'} do pedido ([] se não vieram).
    A primeira base é de todos; admin já vê todas, mas as marcadas ficam gravadas para se ele deixar de ser admin."""
    passos = []
    marcadas = dados.get('bases')
    if marcadas is not None:
        configuradas = bases.configuradas()
        if not isinstance(marcadas, dict) or any(k not in configuradas or not isinstance(v, bool) for k, v in marcadas.items()):
            raise cadastro.Recusado('Lista de bases inválida.')
        extras = [b for b, v in marcadas.items() if v and b != bases.principal()]
        passos.append(('bases', ','.join(extras) or '-'))
    if 'base' in dados:
        base = bases.normalizar(dados['base']) if isinstance(dados['base'], str) else None
        if base is None or base not in bases.configuradas():
            raise cadastro.Recusado('Base padrão inválida.')
        passos.append(('base', '-' if base == bases.principal() else base))
    return passos


def _texto_agentes(u, acesso):
    """Converte "quais agentes a pessoa usa" no formato do cadastro (agentes liberados / tirados). Agente aberto
    marcado não precisa de nada; restrito marcado é liberado; qualquer um desmarcado é tirado (vale até para admin).
    Nomes que o painel não conhece (agente removido ou de outra versão) ficam como estão."""
    conhecidos = set(agente.AGENTES)
    liberar = [n for n in u.get('agentes') or [] if n not in conhecidos]
    tirar = [n for n in u.get('sem_agentes') or [] if n not in conhecidos]
    for nome, a in agente.AGENTES.items():
        quer = acesso.get(nome)
        if quer is None:
            quer_liberar, quer_tirar = nome in (u.get('agentes') or []), nome in (u.get('sem_agentes') or [])
        else:
            quer_liberar, quer_tirar = quer and a.restrito, not quer
        if quer_liberar:
            liberar.append(nome)
        if quer_tirar:
            tirar.append(nome)
    return ','.join(liberar + ['-' + n for n in tirar]) or '-'


def _confirmar_admin(eu_u, dados):
    """Dar admin ou dar senha provisória a outro admin pede a senha de quem faz (máquina esquecida logada não
    basta). Mesmo limite de tentativas da troca de senha."""
    chave = f'senha:{eu_u["login"]}'
    bloqueado, ate, _ = _tentativa(chave)
    if bloqueado:
        raise cadastro.Recusado(f'Muitas tentativas. Tente de novo às {ate:%H:%M}.')
    if not check_password_hash(eu_u['senha_hash'], str(dados.get('senha_admin') or '')):
        log.warning('Confirmação de senha de admin recusada para %s', eu_u['login'])
        time.sleep(1)
        raise cadastro.Recusado('Confirme com a sua senha (campo "Sua senha") para dar admin ou trocar a senha de um admin.')
    with _falhas_lock:
        _falhas.pop(chave, None)


def _recusado(erro, status=400):
    return jsonify(erro=str(erro)), status


@app.get('/api/usuarios')
def api_usuarios():
    _admin()
    return _resposta_usuarios()


@app.post('/api/usuarios')
def api_usuario_criar():
    """{login, nome, senha, admin, acesso: {agente: bool}, bases?: {base: bool}, base?}. A senha é provisória: a pessoa cria a dela ao entrar."""
    eu_u = _admin()
    eu = eu_u['login']
    dados = request.get_json(silent=True) or {}
    try:
        login_ = cadastro.normalizar_login(str(dados.get('login') or ''))
        acesso = _acesso_pedido(dados)
        if dados.get('admin') is True:
            _confirmar_admin(eu_u, dados)
        if not isinstance(dados.get('nome'), str) or not dados['nome'].strip():
            raise cadastro.Recusado('Escreva o nome.')
        passos = [('criar', dados['nome'], str(dados.get('senha') or ''), True)]
        if dados.get('admin') is True:
            passos.append(('admin', None))
        if acesso:
            passos.append(('agentes', lambda u: _texto_agentes(u, acesso)))
        passos += _passos_bases(dados) + _passos_limite(dados)
        copiar_de = dados.get('copiar_de') if isinstance(dados.get('copiar_de'), str) else None
        cadastro.aplicar(login_, passos)
    except cadastro.Recusado as e:
        return _recusado(e)
    log.info('Usuário %s criado por %s', login_, eu)
    novo = cadastro.todos().get(login_) or {}
    _acao('usuario_criar', login_, nome=novo.get('nome'), admin=bool(novo.get('admin')), copiou_acessos_de=copiar_de,
          **_retrato(novo))
    return _resposta_usuarios(201, ok=f'Usuário {login_} criado. Passe a senha provisória para a pessoa.')


def _passos_limite(dados):
    """{limite: número | '' | null}: limite mensal da pessoa em US$ ('' ou null = o padrão do painel)."""
    if 'limite' not in dados:
        return []
    v = dados['limite']
    if v is None or v == '':
        return [('limite', '-')]
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise cadastro.Recusado('Limite inválido.')
    return [('limite', str(v))]


_CAMPOS_RETRATO = ('nome', 'admin', 'ativo', 'agentes', 'sem_agentes', 'bases', 'base', 'limite_mensal_usd')


def _retrato(u):
    """O que o histórico guarda de um cadastro (nunca senha, hash nem versão de sessão)."""
    return {k: u.get(k) for k in ('agentes', 'sem_agentes', 'bases', 'base', 'limite_mensal_usd') if u.get(k) not in (None, '', [])}


def _historico_alteracao(login_, antes, depois):
    """Uma linha por tipo de mudança: dar/tirar admin e ativar/desativar à parte, para dar para filtrar."""
    if bool(antes.get('admin')) != bool(depois.get('admin')):
        _acao('admin_dar' if depois.get('admin') else 'admin_tirar', login_)
    if bool(antes.get('ativo')) != bool(depois.get('ativo')):
        _acao('usuario_ativar' if depois.get('ativo') else 'usuario_desativar', login_)
    vazio = lambda v: None if v in (None, '', []) else v  # noqa: E731 - "sem bases" gravado como [] ou ausente é igual
    outros = {k: {'de': vazio(antes.get(k)), 'para': vazio(depois.get(k))} for k in _CAMPOS_RETRATO
              if k not in ('admin', 'ativo') and vazio(antes.get(k)) != vazio(depois.get(k))}
    if outros:
        _acao('usuario_alterar', login_, **outros)


def _alvo(login_):
    u = cadastro.todos().get(login_)
    if not u:
        abort(404)
    return u


@app.post('/api/usuarios/<login_>')
def api_usuario_alterar(login_):
    """Alterações parciais: {nome?, admin?, ativo?, acesso?, bases?, base?}. O admin não tira o próprio admin nem se desativa
    (pede a outro admin ou usa a linha de comando): assim sempre sobra um admin."""
    eu_u = _admin()
    eu = eu_u['login']
    alvo = _alvo(login_)
    dados = request.get_json(silent=True) or {}
    try:
        acesso = _acesso_pedido(dados)
        for campo in ('admin', 'ativo'):
            if campo in dados and not isinstance(dados[campo], bool):
                raise cadastro.Recusado('Pedido inválido.')
        if login_ == eu and (dados.get('admin') is False or dados.get('ativo') is False):
            raise cadastro.Recusado('Você não pode tirar o seu próprio admin nem se desativar. Peça a outro admin.')
        if dados.get('admin') is True and not alvo.get('admin'):
            _confirmar_admin(eu_u, dados)
        passos = []
        if 'nome' in dados:
            if not isinstance(dados['nome'], str) or not dados['nome'].strip():
                raise cadastro.Recusado('Escreva o nome.')
            passos.append(('alterar', dados['nome']))
        if 'admin' in dados:  # admin/comum e ativar/desativar repetidos não mudam nada: sempre manda o pedido
            passos.append(('admin' if dados['admin'] else 'comum', None))
        if acesso is not None:
            passos.append(('agentes', lambda u: _texto_agentes(u, acesso)))
        passos += _passos_bases(dados) + _passos_limite(dados)
        if 'ativo' in dados:
            passos.append(('ativar' if dados['ativo'] else 'desativar', None))
        if not passos:
            raise cadastro.Recusado('Nada para alterar.')
        cadastro.aplicar(login_, passos)
    except cadastro.Recusado as e:
        return _recusado(e)
    log.info('Usuário %s alterado por %s: %s', login_, eu, ', '.join(p[0] for p in passos))
    _historico_alteracao(login_, alvo, cadastro.todos().get(login_) or {})
    return _resposta_usuarios(ok='Alterações salvas.')


@app.post('/api/usuarios/<login_>/senha')
def api_usuario_senha(login_):
    """Senha provisória dada pelo admin: as sessões da pessoa saem e ela cria a própria senha ao entrar."""
    eu_u = _admin()
    eu = eu_u['login']
    alvo = _alvo(login_)
    if login_ == eu:
        return _recusado('Para trocar a sua senha use "Alterar senha".')
    dados = request.get_json(silent=True) or {}
    senha = str(dados.get('senha') or '')
    try:
        if alvo.get('admin'):
            _confirmar_admin(eu_u, dados)
        cadastro.executar('senha', login_, senha=senha, provisoria=True)
    except cadastro.Recusado as e:
        return _recusado(e)
    with _falhas_lock:
        _falhas.pop(f'senha:{login_}', None)
    log.info('Senha provisória de %s definida por %s', login_, eu)
    _acao('usuario_senha_provisoria', login_, admin_alvo=bool(alvo.get('admin')))
    return _resposta_usuarios(ok=f'Senha provisória definida. {login_} cria a própria senha ao entrar.')


@app.post('/api/usuarios/<login_>/remover')
def api_usuario_remover(login_):
    """Tira do cadastro. As conversas e o gasto continuam no registro (com o login); o login não pode ser reusado."""
    eu = _admin()['login']
    alvo = _alvo(login_)
    if login_ == eu:
        return _recusado('Você não pode remover a si mesmo.')
    try:
        cadastro.executar('remover', login_)
    except cadastro.Recusado as e:
        return _recusado(e)
    log.info('Usuário %s removido por %s', login_, eu)
    _acao('usuario_remover', login_, nome=alvo.get('nome'))
    return _resposta_usuarios(ok=f'Usuário {login_} removido.')


@app.post('/api/usuarios/<login_>/encerrar-sessoes')
def api_usuario_encerrar_sessoes(login_):
    """Tira a pessoa de todas as sessões abertas sem mexer na senha (sessao_versao conferida no proteger())."""
    eu = _admin()['login']
    _alvo(login_)
    if login_ == eu:
        return _recusado('Para sair das suas sessões use "Sair".')
    try:
        cadastro.executar('encerrar_sessoes', login_)
    except cadastro.Recusado as e:
        return _recusado(e)
    SESSOES.sair(login_)
    log.info('Sessões de %s encerradas por %s', login_, eu)
    _acao('sessoes_encerrar', login_)
    return _resposta_usuarios(ok=f'Sessões de {login_} encerradas. A senha continua a mesma.')


ACOES_LOTE = ('desativar', 'liberar', 'tirar')


@app.post('/api/usuarios/lote')
def api_usuarios_lote():
    """{logins: [...], acao: desativar | liberar | tirar, agente?}: tudo ou nada. O admin nunca se desativa em lote."""
    eu = _admin()['login']
    dados = request.get_json(silent=True) or {}
    logins, acao_ = dados.get('logins'), dados.get('acao')
    cadastrados = cadastro.todos()
    try:
        if acao_ not in ACOES_LOTE:
            raise cadastro.Recusado('Ação em lote inválida.')
        if (not isinstance(logins, list) or not logins or len(logins) > 500
                or any(not isinstance(l, str) or l not in cadastrados for l in logins)):
            raise cadastro.Recusado('Escolha as pessoas na lista.')
        logins = list(dict.fromkeys(logins))
        nome_agente = dados.get('agente')
        if acao_ == 'desativar':
            if eu in logins:
                raise cadastro.Recusado('Você está na seleção: tire o seu nome antes de desativar em lote.')
            passos = [(l, [('desativar', None)]) for l in logins]
        else:
            if nome_agente not in agente.AGENTES:
                raise cadastro.Recusado('Escolha o agente.')
            acesso = {nome_agente: acao_ == 'liberar'}
            passos = [(l, [('agentes', lambda u, a=acesso: _texto_agentes(u, a))]) for l in logins]
        cadastro.aplicar_varios(passos)
    except cadastro.Recusado as e:
        return _recusado(e)
    log.info('Ação em lote %s (%s) por %s: %s', acao_, nome_agente or '-', eu, ', '.join(logins))
    nome_acao = {'desativar': 'usuario_desativar', 'liberar': 'agente_liberar', 'tirar': 'agente_tirar'}[acao_]
    for l in logins:
        _acao(nome_acao, l, lote=True, agente=nome_agente if acao_ != 'desativar' else None)
    titulo = agente.AGENTES[nome_agente].titulo if nome_agente in agente.AGENTES else ''
    feito = {'desativar': 'desativada(s)', 'liberar': f'com o agente {titulo} liberado',
             'tirar': f'sem o agente {titulo}'}[acao_]
    return _resposta_usuarios(ok=f'{len(logins)} pessoa(s) {feito}.')


# --- histórico, configurações, auditoria de consultas e aviso para todos (só admin) ---
def _data_arg(nome):
    """Data AAAA-MM-DD do query string (None se vazia); 400 se inválida."""
    texto = (request.args.get(nome) or '').strip()
    if not texto:
        return None
    try:
        return datetime.strptime(texto, '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        abort(400)


@app.get('/api/admin/acoes')
def api_admin_acoes():
    _admin()
    antes = request.args.get('antes', type=int)
    lista, total, admins, tipos = registro.acoes(
        admin=request.args.get('admin') or None, alvo=(request.args.get('alvo') or '').strip()[:60] or None,
        acao=request.args.get('acao') or None, inicio=_data_arg('inicio'), fim=_data_arg('fim'),
        antes_de=antes, limite=50)
    return jsonify(acoes=lista, total=total, admins=admins, tipos=tipos, mais=len(lista) == 50)


def _modelos_validos():
    return sorted(registro.PRECOS)


@app.get('/api/admin/config')
def api_admin_config():
    _admin()
    return jsonify(config_admin.resumo(list(agente.AGENTES), _modelos_validos())
                   | {'titulos': {a.nome: a.titulo for a in agente.AGENTES.values()}})


@app.post('/api/admin/config')
def api_admin_config_gravar():
    """{credito_mensal_usd?, limite_mensal_usuario_usd?, modelos?: {agente: modelo}, senha_admin}. Grava em
    dados/config_admin.json (nunca no .env): vale mais que o ambiente. Vazio = volta ao ambiente / padrão."""
    eu_u = _admin()
    dados = request.get_json(silent=True) or {}
    try:
        _confirmar_admin(eu_u, dados)
        mudou = config_admin.gravar({k: v for k, v in dados.items() if k != 'senha_admin'},
                                    list(agente.AGENTES), _modelos_validos())
    except (cadastro.Recusado, config_admin.Recusado) as e:
        return _recusado(e)
    for campo, antes, depois in mudou:
        _acao('config_alterar', campo, antes=antes, depois=depois)
    log.info('Configurações alteradas por %s: %s', eu_u['login'], ', '.join(c for c, _, _ in mudou) or 'nada')
    return jsonify(config_admin.resumo(list(agente.AGENTES), _modelos_validos())
                   | {'titulos': {a.nome: a.titulo for a in agente.AGENTES.values()},
                      'ok': 'Configurações salvas.' if mudou else 'Nada mudou.'})


@app.get('/api/admin/auditoria/opcoes')
def api_admin_auditoria_opcoes():
    """Listas dos filtros da auditoria: pessoas cadastradas e consultas ao ERP."""
    _admin()
    nomes = {u['login']: u['nome'] for u in cadastro.publicos()}
    rotulos = agente.rotulos()
    return jsonify(pessoas=[{'login': l, 'nome': n} for l, n in sorted(nomes.items(), key=lambda x: (x[1] or x[0]).lower())],
                   consultas=[{'nome': k, 'titulo': v} for k, v in sorted(rotulos.items(), key=lambda x: x[1].lower())])


@app.get('/api/admin/auditoria')
def api_admin_auditoria():
    """Quem consultou um termo (documento, venda, produto) no ERP. A própria busca vai para o histórico."""
    _admin()
    termo = (request.args.get('termo') or '').strip()[:60]
    if len(re.sub(r'[^0-9A-Za-z]', '', termo)) < 3:
        return _recusado('Escreva pelo menos 3 letras ou números (documento, venda, produto...).')
    hoje = datetime.now().date()
    inicio = _data_arg('inicio') or (hoje - timedelta(days=90)).isoformat()
    fim = _data_arg('fim') or hoje.isoformat()
    if inicio > fim:
        return _recusado('A data inicial é depois da final.')
    pessoa = request.args.get('pessoa') or None
    ferramenta = request.args.get('ferramenta') or None
    lista, total = registro.quem_consultou(termo, inicio, fim, login=pessoa, ferramenta=ferramenta)
    _acao('auditoria_buscar', termo, inicio=inicio, fim=fim, pessoa=pessoa, consulta=ferramenta, achados=total)
    nomes = {u['login']: u['nome'] for u in cadastro.publicos()}
    rotulos = agente.rotulos()
    for l in lista:
        l['nome'] = nomes.get(l['login']) or l['login']
        l['consulta'] = rotulos.get(l['ferramenta'], l['ferramenta'])
    return jsonify(resultados=lista, total=total, inicio=inicio, fim=fim, termo=termo)


def _validade_aviso(texto):
    """'AAAA-MM-DDTHH:MM' (input datetime-local) -> 'AAAA-MM-DD HH:MM:00', no futuro e em até 90 dias."""
    try:
        quando = datetime.strptime(str(texto or '').strip()[:16], '%Y-%m-%dT%H:%M')
    except ValueError:
        raise cadastro.Recusado('Escolha até quando o aviso vale.') from None
    agora_ = datetime.now()
    if quando <= agora_:
        raise cadastro.Recusado('A validade precisa ser no futuro.')
    if quando > agora_ + timedelta(days=90):
        raise cadastro.Recusado('O aviso pode valer no máximo 90 dias.')
    return quando.strftime('%Y-%m-%d %H:%M:00')


@app.get('/api/admin/aviso')
def api_admin_aviso():
    _admin()
    return jsonify(aviso=registro.aviso_geral(incluir_vencido=True), max=registro.MAX_AVISO)


@app.post('/api/admin/aviso')
def api_admin_aviso_criar():
    """{texto, nivel: info | atencao, valido_ate: 'AAAA-MM-DDTHH:MM'}: troca o aviso em vigor."""
    eu = _admin()['login']
    dados = request.get_json(silent=True) or {}
    texto = ' '.join(str(dados.get('texto') or '').split())
    try:
        if not texto:
            raise cadastro.Recusado('Escreva o aviso.')
        if len(texto) > registro.MAX_AVISO:
            raise cadastro.Recusado(f'O aviso pode ter no máximo {registro.MAX_AVISO} caracteres.')
        if dados.get('nivel') not in registro.NIVEIS_AVISO:
            raise cadastro.Recusado('Nível inválido.')
        valido_ate = _validade_aviso(dados.get('valido_ate'))
    except cadastro.Recusado as e:
        return _recusado(e)
    aviso_id = registro.criar_aviso_geral(texto, dados['nivel'], valido_ate, eu)
    log.info('Aviso para todos %s publicado por %s', aviso_id, eu)
    _acao('aviso_publicar', f'aviso {aviso_id}', texto=texto, nivel=dados['nivel'], valido_ate=valido_ate)
    return jsonify(aviso=registro.aviso_geral(incluir_vencido=True), max=registro.MAX_AVISO,
                   ok='Aviso publicado. Aparece no topo do chat de todos.'), 201


@app.post('/api/admin/aviso/encerrar')
def api_admin_aviso_encerrar():
    eu = _admin()['login']
    atual = registro.aviso_geral(incluir_vencido=True)
    if not registro.encerrar_aviso_geral():
        return _recusado('Não há aviso para tirar.')
    _acao('aviso_encerrar', f'aviso {atual["id"]}' if atual else '')
    log.info('Aviso para todos encerrado por %s', eu)
    return jsonify(aviso=None, max=registro.MAX_AVISO, ok='Aviso tirado do chat.')


@app.get('/api/aviso-geral')
def api_aviso_geral():
    """O aviso em vigor, para a faixa do chat (qualquer pessoa logada)."""
    a = registro.aviso_geral()
    return jsonify(aviso={k: a[k] for k in ('id', 'texto', 'nivel', 'valido_ate')} if a else None)


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(413)
def erro_http(e):
    if request.path.startswith('/api/'):
        return jsonify(erro={400: 'Pedido inválido.', 403: 'Sem permissão.', 413: 'Pedido grande demais.'}.get(
            e.code, 'Não encontrado.')), e.code
    return render_template('erro.html', codigo=e.code, usuario=usuario_atual()), e.code


def configurar_log():
    """Log no console e em dados/logs/painel.log (5 arquivos de 2 MB), para o TI achar a causa de um erro depois."""
    from logging.handlers import RotatingFileHandler
    formato = logging.Formatter('%(asctime)s %(levelname)s %(name)s: %(message)s')
    raiz = logging.getLogger()
    raiz.setLevel(logging.INFO)
    if any(getattr(h, '_painel', False) for h in raiz.handlers):
        return  # já configurado (main chamado de novo no mesmo processo)
    console = logging.StreamHandler()
    console.setFormatter(formato)
    console._painel = True
    raiz.addHandler(console)
    pasta = BASE_DIR / 'dados' / 'logs'
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        arquivo = RotatingFileHandler(pasta / 'painel.log', maxBytes=2 * 1024 * 1024, backupCount=5, encoding='utf-8')
    except OSError as erro:
        log.warning('Sem log em arquivo (%s): só no console.', erro)
        return
    arquivo.setFormatter(formato)
    raiz.addHandler(arquivo)


def main():
    configurar_log()
    log.info('Configuração lida de: %s', ', '.join(ARQUIVOS_ENV) or 'nenhum arquivo (só variáveis do processo)')
    if not usuarios():
        log.warning('Nenhum usuário ativo: crie com "python usuarios.py criar <login> \\"<Nome>\\"".')
    try:  # DB_BASES errado: avisa na subida, em vez de quebrar toda página depois
        log.info('Bases do ERP: %s (com estoque: %s)', ', '.join(bases.configuradas()), ', '.join(sorted(bases.com_estoque())))
    except bases.ConfiguracaoInvalida as erro:
        raise SystemExit(f'Configuração inválida: {erro}') from None
    from waitress import serve
    porta = int(os.environ.get('PORT') or PORTA_PADRAO)
    host = os.environ.get('HOST') or '127.0.0.1'
    log.info('Painel de agentes em http://%s:%s (modelo %s, esforço %s)', host, porta, agente.modelo(), agente.esforco())
    serve(app, host=host, port=porta, threads=12)


if __name__ == '__main__':
    main()
