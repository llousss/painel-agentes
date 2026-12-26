"""Usuários do painel de agentes, guardados em usuarios.json na pasta do app (fora do git).

    python usuarios.py criar rafael "Rafael Prado"      (pede a senha duas vezes)
    python usuarios.py admin rafael                      (vê a tela de uso e custos de todos)
    python usuarios.py comum rafael                      (tira o admin)
    python usuarios.py agentes ana financeiro            (libera agentes restritos; "-" volta ao padrão)
    python usuarios.py agentes ana -vendas               (tira um agente aberto; junto: financeiro,-vendas)
    python usuarios.py bases ana norte,sul               (libera bases do ERP além da primeira; "-" tira as extras)
    python usuarios.py base ana norte                    (base padrão da pessoa; "-" volta para a primeira)
    python usuarios.py limite ana 8                      (limite mensal da pessoa em US$; "-" volta ao padrão)
    python usuarios.py encerrar_sessoes ana              (derruba as sessões abertas sem trocar a senha)
    python usuarios.py senha rafael
    python usuarios.py desativar rafael
    python usuarios.py ativar rafael
    python usuarios.py remover rafael
    python usuarios.py listar

    python usuarios.py json      (para outro programa: um pedido JSON na entrada, resposta JSON na saída)

Contrato do modo json (quem chama usa o python do .venv, na pasta do app):
    entrada: {"acao": "listar" | "criar" | "alterar" | "senha" | "ativar" | "desativar" | "remover",
              "login": "rafael", "nome": "Rafael Prado", "senha": "..."}
    saída:   {"ok": true, "usuarios": [{"login", "nome", "ativo", "criado_em", "admin"}]}  ou  {"ok": false, "erro": "..."}
A senha vai pela entrada (nunca na linha de comando, que aparece na lista de processos) e nunca volta.
Quem é criado pelo modo json nasce sem admin; admin pela linha de comando, na pasta do serviço, ou por outro admin
na tela Uso e custos do próprio painel (onde também se cria, edita, libera agentes, troca senha e remove).

Senha definida por um admin na tela (criar ou redefinir) é provisória: "trocar_senha" fica marcado e a pessoa só
usa o painel depois de criar a própria senha em "Alterar senha".

O app relê o arquivo quando ele muda: criar, trocar senha, desativar ou remover vale na hora, sem reiniciar.
"""
import getpass
import json
import os
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from werkzeug.security import generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
LOGIN_VALIDO = re.compile(r'^[a-z0-9._-]{2,30}$')
SENHA_MIN = 8
SENHA_MAX = 128
# scrypt: hash lento e que gasta memória (64 MiB por tentativa), recomendado pela OWASP. Computação quântica não
# quebra hash de senha (o ganho do algoritmo de Grover é pequeno contra um custo assim); o que protege é o custo alto
# e o sal único de cada senha. Hash antigo, de custo menor, é refeito no próximo login (ver precisa_refazer_hash).
METODO_HASH = 'scrypt:65536:8:2'
SENHAS_FRACAS = {'12345678', '123456789', '1234567890', '87654321', 'senha123', 'senha1234', 'password', 'qwerty123',
                 'abcd1234', 'mudar123', 'trocar123', '11111111', '00000000'}
ACOES = ('listar', 'criar', 'alterar', 'senha', 'ativar', 'desativar', 'remover')
ACOES_CLI = ACOES + ('admin', 'comum', 'agentes', 'bases', 'base', 'limite', 'encerrar_sessoes')
LIMITE_MAXIMO = 1000.0  # US$ por mês por pessoa: acima disso é erro de digitação
AGENTE_VALIDO = re.compile(r'^[a-z]{2,30}$')
BASE_VALIDA = re.compile(r'^[A-Z][A-Z0-9_]{1,14}$')

_cache = {'chave': None, 'usuarios': {}}
_cache_lock = threading.Lock()


class Recusado(Exception):
    pass


def arquivo():
    return Path(os.environ.get('PAINEL_AGENTES_USUARIOS') or BASE_DIR / 'usuarios.json')


def todos():
    """{login: {login, nome, ativo, criado_em, senha_hash}}. Relido só quando o arquivo muda."""
    caminho = arquivo()
    try:
        st = caminho.stat()
    except FileNotFoundError:
        return {}
    chave = (str(caminho), st.st_mtime_ns, st.st_size)
    with _cache_lock:
        if _cache['chave'] != chave:
            dados = json.loads(caminho.read_text(encoding='utf-8'))
            _cache['usuarios'] = {u['login']: u for u in dados.get('usuarios', []) if LOGIN_VALIDO.match(u.get('login', ''))}
            _cache['chave'] = chave
        return {k: dict(v) for k, v in _cache['usuarios'].items()}


def _gravar(lista):
    caminho = arquivo()
    temp = caminho.with_name(f'{caminho.name}.{os.getpid()}.tmp')
    dados = {'usuarios': sorted(lista.values(), key=lambda u: u['login'])}
    temp.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding='utf-8')
    # Quem lê ao mesmo tempo vê o arquivo antigo ou o novo, nunca pela metade. No Windows a troca falha se o
    # app estiver lendo o arquivo naquele instante: tenta de novo por um instante.
    for tentativa in range(20):
        try:
            os.replace(temp, caminho)
            return
        except PermissionError:
            if tentativa == 19:
                temp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def publicos():
    return [{k: u.get(k) for k in ('login', 'nome', 'ativo', 'criado_em')}
            | {'admin': bool(u.get('admin')), 'agentes': list(u.get('agentes') or []),
               'sem_agentes': list(u.get('sem_agentes') or []), 'trocar_senha': bool(u.get('trocar_senha')),
               'bases': list(u.get('bases') or []), 'base': u.get('base') or '',
               'limite_mensal_usd': u.get('limite_mensal_usd')}
            for u in sorted(todos().values(), key=lambda u: u['login'])]


def normalizar_login(texto):
    login = (texto or '').strip().lower()
    if not LOGIN_VALIDO.match(login):
        raise Recusado('Login inválido: de 2 a 30 letras minúsculas, números, ponto, hífen ou sublinhado (sem espaço).')
    return login


def validar_senha(senha, login=''):
    """Regras da senha (iguais na linha de comando e na tela "Alterar senha"); levanta Recusado."""
    senha = senha or ''
    if len(senha) < SENHA_MIN:
        raise Recusado(f'A senha precisa de pelo menos {SENHA_MIN} caracteres.')
    if len(senha) > SENHA_MAX:
        raise Recusado(f'A senha pode ter no máximo {SENHA_MAX} caracteres.')
    minuscula = senha.lower()
    if len(set(minuscula)) < 3 or minuscula in SENHAS_FRACAS:
        raise Recusado('Essa senha é fácil de adivinhar. Escolha outra.')
    if len(login or '') >= 4 and login.lower() in minuscula:  # login curto (ex.: "ti") barraria senhas comuns
        raise Recusado('A senha não pode conter o seu usuário.')


def _hash(senha, login=''):
    validar_senha(senha, login)
    return generate_password_hash(senha, method=METODO_HASH)


def precisa_refazer_hash(senha_hash):
    """True se o hash foi feito com custo diferente do atual (refazer no próximo login, com a senha digitada)."""
    return not str(senha_hash or '').startswith(METODO_HASH + '$')


def refazer_hash(login, senha):
    """Grava o hash da mesma senha com o custo atual. Não valida as regras (a senha já era a da pessoa)."""
    with _escrita_lock:
        lista = todos()
        if login in lista and precisa_refazer_hash(lista[login].get('senha_hash')):
            lista[login]['senha_hash'] = generate_password_hash(senha, method=METODO_HASH)
            _gravar(lista)


_escrita_lock = threading.Lock()


def executar(acao, login=None, nome=None, senha=None, provisoria=False):
    """Uma operação sobre os usuários; levanta Recusado com a mensagem para a tela. provisoria=True (criar ou
    senha, pela tela do admin) obriga a pessoa a trocar a senha no próximo acesso."""
    if acao not in ACOES_CLI:
        raise Recusado(f'Ação desconhecida: {acao}')
    if acao == 'listar':
        return
    with _escrita_lock:
        lista = todos()
        _mudar(lista, acao, login, nome, senha, provisoria)
        _gravar(lista)


def aplicar(login, passos):
    """Várias operações num usuário, gravadas de uma vez só: se uma é recusada, nenhuma vale. passos = lista de
    (acao, nome) ou (acao, nome, senha, provisoria); nome pode ser uma função que recebe o usuário como está
    naquele passo (para montar a lista de agentes a partir do estado atual, dentro da trava)."""
    with _escrita_lock:
        lista = todos()
        login = normalizar_login(login)
        for passo in passos:
            acao, nome, senha, provisoria = (tuple(passo) + (None, None, False))[:4]
            if acao not in ACOES_CLI or acao == 'listar':
                raise Recusado(f'Ação desconhecida: {acao}')
            if callable(nome):
                nome = nome(lista.get(login) or {})
            _mudar(lista, acao, login, nome, senha, provisoria)
        _gravar(lista)


def aplicar_varios(passos_por_login):
    """[(login, passos)] gravados de uma vez só (ações em lote): se um passo de qualquer pessoa é recusado, nada
    vale."""
    with _escrita_lock:
        lista = todos()
        for login, passos in passos_por_login:
            login = normalizar_login(login)
            for passo in passos:
                acao, nome, senha, provisoria = (tuple(passo) + (None, None, False))[:4]
                if acao not in ACOES_CLI or acao == 'listar':
                    raise Recusado(f'Ação desconhecida: {acao}')
                if callable(nome):
                    nome = nome(lista.get(login) or {})
                _mudar(lista, acao, login, nome, senha, provisoria)
        _gravar(lista)


def _mudar(lista, acao, login, nome, senha, provisoria=False):
    """Aplica uma operação na lista em memória (quem chama grava)."""
    login = normalizar_login(login)
    atual = lista.get(login)
    nome = (nome or '').strip()[:60]
    if acao == 'criar':
        if atual:
            raise Recusado(f'O usuário {login} já existe.')
        import registro  # leve (sqlite); aqui para valer também na linha de comando e no modo json
        if registro.tem_historico(login):
            raise Recusado(f'O login {login} já foi de alguém removido e tem conversas gravadas. Use outro login.')
        lista[login] = {'login': login, 'nome': nome or login.capitalize(), 'ativo': True, 'admin': False,
                        'criado_em': datetime.now().isoformat(timespec='seconds'), 'senha_hash': _hash(senha, login)}
        if provisoria:
            lista[login]['trocar_senha'] = True
    elif not atual:
        raise Recusado(f'O usuário {login} não existe.')
    elif acao == 'alterar':
        atual['nome'] = nome or atual['nome']
    elif acao == 'senha':
        atual['senha_hash'] = _hash(senha, login)  # muda a marca da sessão: quem estava logado sai
        if provisoria:
            atual['trocar_senha'] = True
        else:
            atual.pop('trocar_senha', None)
    elif acao == 'ativar':
        atual['ativo'] = True
    elif acao in ('admin', 'comum'):
        atual['admin'] = acao == 'admin'
    elif acao == 'agentes':
        # A lista inteira de uma vez: "financeiro" libera, "-vendas" tira, "-" sozinho volta ao padrão.
        itens = {n.strip().lower() for n in re.split(r'[,\s]+', nome or '') if n.strip() and n.strip() != '-'}
        liberar = sorted(n for n in itens if not n.startswith('-'))
        tirar = sorted(n[1:] for n in itens if n.startswith('-'))
        if any(not AGENTE_VALIDO.match(n) for n in liberar + tirar) or set(liberar) & set(tirar):
            raise Recusado('Agentes inválidos: use os nomes separados por vírgula, ex.: financeiro,-vendas')
        atual['agentes'] = liberar
        atual['sem_agentes'] = tirar
    elif acao == 'bases':
        # Bases do ERP liberadas além da primeira, a lista inteira de uma vez; "-" tira as extras.
        nomes = sorted({n.strip().upper() for n in re.split(r'[,\s]+', nome or '') if n.strip() and n.strip() != '-'})
        if any(not BASE_VALIDA.match(n) for n in nomes):
            raise Recusado('Bases inválidas: use os nomes separados por vírgula, ex.: norte,sul')
        atual['bases'] = nomes
        if atual.get('base') and atual['base'] not in nomes and not atual.get('admin'):
            atual['base'] = ''  # a padrão era uma das tiradas: volta para a primeira
    elif acao == 'base':
        base = (nome or '').strip().upper()
        if base in ('', '-'):
            atual['base'] = ''
        elif not BASE_VALIDA.match(base):
            raise Recusado('Base inválida. Ex.: norte')
        elif base not in (atual.get('bases') or []) and not atual.get('admin'):
            raise Recusado(f'Libere a base {base} para {login} antes de torná-la a padrão.')
        else:
            atual['base'] = base
    elif acao == 'limite':
        # limite mensal da pessoa em US$; vazio ou "-" volta ao limite padrão do painel
        texto = (nome or '').strip().replace(',', '.')
        if texto in ('', '-'):
            atual.pop('limite_mensal_usd', None)
        else:
            try:
                valor = round(float(texto), 2)
            except ValueError:
                raise Recusado('Limite inválido: use um valor em US$, ex.: 8 ou 12,50.') from None
            if not 0 <= valor <= LIMITE_MAXIMO:
                raise Recusado(f'O limite precisa ficar entre US$ 0 e US$ {LIMITE_MAXIMO:.0f}.')
            atual['limite_mensal_usd'] = valor
    elif acao == 'encerrar_sessoes':
        # conferido junto com a marca da senha a cada pedido: as sessões abertas saem, a senha continua
        atual['sessao_versao'] = int(atual.get('sessao_versao') or 0) + 1
    elif acao in ('desativar', 'remover'):
        if atual['ativo'] and not any(u['ativo'] for k, u in lista.items() if k != login):
            raise Recusado('É o único usuário ativo: sem ele ninguém entra e o app não sobe. Crie outro antes.')
        if acao == 'desativar':
            atual['ativo'] = False
        else:
            del lista[login]
    else:  # nunca cair em remover por engano
        raise Recusado(f'Ação desconhecida: {acao}')


def modo_json():
    # UTF-8 nos dois sentidos, independente do código de página do Windows de quem chama.
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        pedido = json.loads(sys.stdin.read() or '{}')
        if pedido.get('acao') not in ACOES:  # admin/comum só pela linha de comando
            raise Recusado(f"Ação desconhecida: {pedido.get('acao')}")
        executar(pedido.get('acao'), pedido.get('login'), pedido.get('nome'), pedido.get('senha'))
        print(json.dumps({'ok': True, 'usuarios': publicos()}, ensure_ascii=False))
    except (Recusado, ValueError, OSError) as erro:
        print(json.dumps({'ok': False, 'erro': str(erro)}, ensure_ascii=False))
        sys.exit(2)


def pedir_senha():
    senha = getpass.getpass('Senha: ')
    if getpass.getpass('Repita a senha: ') != senha:
        sys.exit('As senhas não conferem.')
    return senha


def main(args):
    if args[:1] == ['json']:
        return modo_json()
    if not args or args[0] not in ACOES_CLI or args[0] == 'alterar':
        sys.exit(__doc__)
    acao = args[0]
    if acao == 'listar':
        for u in publicos():
            print(f"{u['login']:<30} {u['nome'] or '':<30} {'ativo' if u['ativo'] else 'desativado':<11} "
                  f"{'admin' if u['admin'] else '':<6} {','.join(u['agentes'] + ['-' + n for n in u['sem_agentes']]):<20} {('bases: ' + ','.join(u['bases'])) if u['bases'] else ''} {('padrão: ' + u['base']) if u['base'] else ''}")
        return
    if len(args) < 2 or (acao in ('agentes', 'bases', 'base', 'limite') and len(args) < 3):
        sys.exit(__doc__)  # sem a lista, "agentes"/"bases" apagariam a configuração da pessoa
    try:
        executar(acao, args[1], args[2] if len(args) > 2 else None,
                 pedir_senha() if acao in ('criar', 'senha') else None)
    except Recusado as erro:
        sys.exit(str(erro))
    print(f'Pronto ({arquivo()}).')


if __name__ == '__main__':
    import configuracao
    configuracao.carregar(BASE_DIR)  # PAINEL_AGENTES_USUARIOS
    main(sys.argv[1:])
