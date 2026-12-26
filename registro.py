"""Registro local do painel (dados/painel.db, SQLite): conversas, histórico enviado à API, consultas e custos.

- historico: as mensagens exatamente como foram à API, só acrescentadas (nunca editadas), para a conversa continuar
  com o cache e com os blocos de raciocínio que o modelo exige de volta sem mudança.
- turnos: pergunta e resposta como aparecem na tela, com o custo de cada uma.
- ferramentas: cada consulta pedida pelo agente, com os parâmetros e quem perguntou (auditoria e LGPD).
- uso: tokens e custo de cada chamada à API.
"""
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# US$ por milhão de tokens: entrada, saída, leitura do cache. Gravação no cache (5 min) = 1,25 x entrada.
PRECOS = {
    'claude-opus-5-5': (4.00, 20.00, 0.20),
    'claude-sonnet-5-5': (2.00, 10.00, 0.10),
    'claude-haiku-5-5': (0.10, 0.50, 0.01),
}
# O Haiku 5.5 custa mais em pedidos acima de 100 mil tokens; essa faixa não é calculada aqui.
PRECO_PADRAO = PRECOS['claude-opus-5-5']

# login com que o comparar_modelos.py grava o gasto (a tela Uso mostra à parte, como script)
LOGIN_COMPARACAO = 'comparacao'

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS conversas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    login TEXT NOT NULL,
    agente TEXT NOT NULL,
    titulo TEXT NOT NULL,
    criada_em TEXT NOT NULL,
    atualizada_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_conversas_login ON conversas (login, atualizada_em);
CREATE TABLE IF NOT EXISTS historico (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversa_id INTEGER NOT NULL REFERENCES conversas (id),
    papel TEXT NOT NULL,
    conteudo TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_historico_conversa ON historico (conversa_id, id);
CREATE TABLE IF NOT EXISTS turnos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversa_id INTEGER NOT NULL REFERENCES conversas (id),
    login TEXT NOT NULL,
    pergunta TEXT NOT NULL,
    resposta TEXT,
    consultas TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    custo_usd REAL NOT NULL DEFAULT 0,
    criado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_turnos_conversa ON turnos (conversa_id, id);
CREATE INDEX IF NOT EXISTS ix_turnos_data ON turnos (criado_em);
CREATE TABLE IF NOT EXISTS ferramentas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    turno_id INTEGER NOT NULL REFERENCES turnos (id),
    login TEXT NOT NULL,
    ferramenta TEXT NOT NULL,
    entrada TEXT NOT NULL,
    ok INTEGER NOT NULL,
    erro TEXT,
    ms INTEGER NOT NULL,
    criado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ferramentas_data ON ferramentas (criado_em);
CREATE TABLE IF NOT EXISTS uso (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    turno_id INTEGER NOT NULL REFERENCES turnos (id),
    login TEXT NOT NULL,
    agente TEXT NOT NULL,
    modelo TEXT NOT NULL,
    entrada INTEGER NOT NULL,
    cache_gravado INTEGER NOT NULL,
    cache_lido INTEGER NOT NULL,
    saida INTEGER NOT NULL,
    custo_usd REAL NOT NULL,
    criado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_uso_data ON uso (criado_em, login);
CREATE INDEX IF NOT EXISTS ix_uso_turno ON uso (turno_id);
CREATE TABLE IF NOT EXISTS sugestoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    turno_id INTEGER NOT NULL REFERENCES turnos (id),
    login TEXT NOT NULL,
    agente TEXT NOT NULL,
    pergunta TEXT NOT NULL,
    falta TEXT NOT NULL,
    criado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_sugestoes_data ON sugestoes (criado_em);
CREATE TABLE IF NOT EXISTS avaliacoes (
    turno_id INTEGER PRIMARY KEY REFERENCES turnos (id),
    login TEXT NOT NULL,
    comentario TEXT NOT NULL DEFAULT '',
    criado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_avaliacoes_data ON avaliacoes (criado_em);
CREATE TABLE IF NOT EXISTS avaliacao_anexos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    turno_id INTEGER NOT NULL REFERENCES turnos (id),
    login TEXT NOT NULL,
    nome TEXT NOT NULL,
    tamanho INTEGER NOT NULL,
    arquivo TEXT NOT NULL,
    criado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_avaliacao_anexos_turno ON avaliacao_anexos (turno_id);
CREATE TABLE IF NOT EXISTS acessos (
    login TEXT PRIMARY KEY,
    ultimo_login TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pedidos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    titulo TEXT NOT NULL,
    agente TEXT NOT NULL,
    agente_resposta TEXT,
    tipo TEXT NOT NULL DEFAULT '',
    situacao TEXT NOT NULL DEFAULT 'novo',
    nota TEXT NOT NULL DEFAULT '',
    teste_turno_id INTEGER,
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL,
    encerrado_em TEXT
);
CREATE TABLE IF NOT EXISTS acoes_admin (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    login TEXT NOT NULL,
    acao TEXT NOT NULL,
    alvo TEXT NOT NULL DEFAULT '',
    detalhes TEXT NOT NULL DEFAULT '{}',
    criado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_acoes_admin_data ON acoes_admin (criado_em);
CREATE TABLE IF NOT EXISTS avisos_gerais (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    texto TEXT NOT NULL,
    nivel TEXT NOT NULL,
    valido_ate TEXT NOT NULL,
    criado_por TEXT NOT NULL,
    criado_em TEXT NOT NULL,
    encerrado_em TEXT
);
"""

# Fila "Consultas que faltaram": cada sugestão do agente entra num pedido; perguntas iguais caem no mesmo pedido aberto.
SITUACOES = ('novo', 'andamento', 'aguardando', 'resolvido', 'descartado')
ENCERRADAS = ('resolvido', 'descartado')
_MARCAS_ENCERRADAS = ','.join('?' * len(ENCERRADAS))
TIPOS = ('', 'consulta_nova', 'ajuste', 'acesso', 'sem_dado', 'atalho', 'correcao')
MAX_TITULO_CORRECAO = 200
MAX_NOTA = 500

_lock = threading.Lock()
_inicio_turno = {}  # turno_id -> time.monotonic() de quando abriu (para gravar duracao_ms ao fechar)


def arquivo():
    return Path(os.environ.get('PAINEL_AGENTES_DB') or BASE_DIR / 'dados' / 'painel.db')


def agora():
    return datetime.now().isoformat(sep=' ', timespec='seconds')


@contextmanager
def conexao():
    caminho = arquivo()
    caminho.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(caminho, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def iniciar():
    with _lock, conexao() as conn:
        conn.executescript(_ESQUEMA)
        # conferida_em: o admin já olhou a resposta errada / a sugestão (sai do "Precisa de atenção")
        for tabela in ('avaliacoes', 'sugestoes'):
            colunas = {l['name'] for l in conn.execute(f'PRAGMA table_info({tabela})')}
            if 'conferida_em' not in colunas:
                conn.execute(f'ALTER TABLE {tabela} ADD COLUMN conferida_em TEXT')
        # pedido_id: o pedido da fila; aviso_visto_em: a pessoa já viu o aviso de "agora tem resposta"
        colunas = {l['name'] for l in conn.execute('PRAGMA table_info(sugestoes)')}
        # origem: 'analise' = posta na fila pela aba Análise (pergunta repetida), sem aviso para quem perguntou
        for coluna in ('pedido_id INTEGER', 'aviso_visto_em TEXT', 'origem TEXT'):
            if coluna.split()[0] not in colunas:
                conn.execute(f'ALTER TABLE sugestoes ADD COLUMN {coluna}')
        _sugestoes_sem_pedido(conn)
        # pedido_id: a correção aberta pelo admin para a resposta errada (pedido tipo 'correcao' na fila)
        if 'pedido_id' not in {l['name'] for l in conn.execute('PRAGMA table_info(avaliacoes)')}:
            conn.execute('ALTER TABLE avaliacoes ADD COLUMN pedido_id INTEGER')
        # duracao_ms: tempo do turno, da pergunta à resposta (turnos de antes desta coluna ficam sem)
        if 'duracao_ms' not in {l['name'] for l in conn.execute('PRAGMA table_info(turnos)')}:
            conn.execute('ALTER TABLE turnos ADD COLUMN duracao_ms INTEGER')
        # pergunta que estava rodando quando o painel parou não termina mais: fecha para a tela não esperar para sempre
        conn.execute("UPDATE turnos SET status = 'erro', resposta = 'A pergunta foi interrompida porque o painel "
                     "reiniciou. Pergunte de novo.' WHERE status = 'andando'")


def custo(modelo, entrada, cache_gravado, cache_lido, saida):
    p_entrada, p_saida, p_cache = PRECOS.get(modelo, PRECO_PADRAO)
    return (entrada * p_entrada + cache_gravado * p_entrada * 1.25 + cache_lido * p_cache + saida * p_saida) / 1_000_000


# --- conversas ---
def criar_conversa(login, agente, titulo):
    momento = agora()
    with conexao() as conn:
        cur = conn.execute('INSERT INTO conversas (login, agente, titulo, criada_em, atualizada_em) VALUES (?, ?, ?, ?, ?)',
                           (login, agente, titulo[:80], momento, momento))
        return cur.lastrowid


def conversa(conversa_id, login):
    """A conversa, se for desse usuário; senão None."""
    with conexao() as conn:
        linha = conn.execute('SELECT * FROM conversas WHERE id = ? AND login = ?', (conversa_id, login)).fetchone()
    return dict(linha) if linha else None


def conversas(login, agente, limite=40):
    with conexao() as conn:
        linhas = conn.execute('SELECT id, titulo, atualizada_em FROM conversas WHERE login = ? AND agente = ? '
                              'ORDER BY atualizada_em DESC, id DESC LIMIT ?', (login, agente, limite)).fetchall()
    return [dict(l) for l in linhas]


def historico(conversa_id):
    with conexao() as conn:
        linhas = conn.execute('SELECT papel, conteudo FROM historico WHERE conversa_id = ? ORDER BY id',
                              (conversa_id,)).fetchall()
    return [{'role': l['papel'], 'content': json.loads(l['conteudo'])} for l in linhas]


def turnos(conversa_id):
    with conexao() as conn:
        linhas = conn.execute('SELECT t.id, t.pergunta, t.resposta, t.consultas, t.status, t.custo_usd, t.criado_em, '
                              'a.turno_id IS NOT NULL AS errada, a.comentario AS comentario_erro, '
                              'p.situacao AS correcao, p.encerrado_em AS correcao_em FROM turnos t '
                              'LEFT JOIN avaliacoes a ON a.turno_id = t.id LEFT JOIN pedidos p ON p.id = a.pedido_id '
                              'WHERE t.conversa_id = ? ORDER BY t.id', (conversa_id,)).fetchall()
        anexos = _anexos_por_turno(conn, 'SELECT turno_id FROM turnos WHERE conversa_id = ?', (conversa_id,))
    return [dict(l) | {'consultas': json.loads(l['consultas']), 'errada': bool(l['errada']),
                       'anexos': anexos.get(l['id'], [])} for l in linhas]


def _anexos_por_turno(conn, filtro, parametros):
    """{turno_id: [anexos]} dos turnos que o SELECT `filtro` (uma coluna turno_id) devolve."""
    por_turno = {}
    for a in conn.execute(f'SELECT id, turno_id, nome, tamanho, criado_em FROM avaliacao_anexos '
                          f'WHERE turno_id IN ({filtro}) ORDER BY id', parametros):
        por_turno.setdefault(a['turno_id'], []).append({k: a[k] for k in ('id', 'nome', 'tamanho', 'criado_em')})
    return por_turno


# --- um turno (pergunta e resposta) ---
def abrir_turno(conversa_id, login, pergunta):
    inicio = time.monotonic()
    with conexao() as conn:
        cur = conn.execute("INSERT INTO turnos (conversa_id, login, pergunta, status, criado_em) VALUES (?, ?, ?, 'andando', ?)",
                           (conversa_id, login, pergunta, agora()))
    _inicio_turno[cur.lastrowid] = inicio
    return cur.lastrowid


def _duracao_ms(conn, turno_id):
    """Milissegundos desde abrir_turno (inclui a espera na fila: é o tempo que a pessoa esperou). Turno aberto por
    outro processo (ou antes de o painel reiniciar): pela hora gravada em criado_em, com precisão de segundo."""
    inicio = _inicio_turno.pop(turno_id, None)
    if inicio is not None:
        return int((time.monotonic() - inicio) * 1000)
    linha = conn.execute('SELECT criado_em FROM turnos WHERE id = ?', (turno_id,)).fetchone()
    try:
        return max(0, int((datetime.now() - datetime.fromisoformat(linha['criado_em'])).total_seconds() * 1000))
    except (TypeError, ValueError):
        return None


def fechar_turno(turno_id, conversa_id, status, resposta, consultas, mensagens_novas):
    """Grava a resposta e, na mesma transação, acrescenta ao histórico as mensagens novas do turno."""
    with conexao() as conn:
        total = conn.execute('SELECT COALESCE(SUM(custo_usd), 0) FROM uso WHERE turno_id = ?', (turno_id,)).fetchone()[0]
        conn.execute('UPDATE turnos SET status = ?, resposta = ?, consultas = ?, custo_usd = ?, duracao_ms = ? WHERE id = ?',
                     (status, resposta, json.dumps(consultas, ensure_ascii=False), total, _duracao_ms(conn, turno_id),
                      turno_id))
        conn.executemany('INSERT INTO historico (conversa_id, papel, conteudo) VALUES (?, ?, ?)',
                         [(conversa_id, m['role'], json.dumps(m['content'], ensure_ascii=False)) for m in mensagens_novas])
        conn.execute('UPDATE conversas SET atualizada_em = ? WHERE id = ?', (agora(), conversa_id))
    return total


def registrar_ferramenta(turno_id, login, ferramenta, entrada, erro, ms):
    with conexao() as conn:
        conn.execute('INSERT INTO ferramentas (turno_id, login, ferramenta, entrada, ok, erro, ms, criado_em) '
                     'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                     (turno_id, login, ferramenta, json.dumps(entrada, ensure_ascii=False), 0 if erro else 1, erro,
                      ms, agora()))


def registrar_uso(turno_id, login, agente, modelo, entrada, cache_gravado, cache_lido, saida):
    valor = custo(modelo, entrada, cache_gravado, cache_lido, saida)
    with conexao() as conn:
        conn.execute('INSERT INTO uso (turno_id, login, agente, modelo, entrada, cache_gravado, cache_lido, saida, '
                     'custo_usd, criado_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                     (turno_id, login, agente, modelo, entrada, cache_gravado, cache_lido, saida, valor, agora()))
    return valor


def _chave_pergunta(pergunta):
    """Pergunta sem diferença de maiúsculas, espaços e pontuação final: a mesma pergunta cai no mesmo pedido."""
    return ' '.join(str(pergunta or '').casefold().split()).rstrip(' ?.!')


def _pedido_para(conn, agente, pergunta, falta, momento, situacao='novo'):
    """O pedido aberto com a mesma pergunta ou um pedido novo. Devolve o id."""
    if situacao not in ENCERRADAS:
        chave = _chave_pergunta(pergunta)
        for linha in conn.execute(
                'SELECT DISTINCT p.id, s.pergunta FROM pedidos p JOIN sugestoes s ON s.pedido_id = p.id '
                f"WHERE p.situacao NOT IN ({_MARCAS_ENCERRADAS}) AND p.tipo <> 'correcao' ORDER BY p.id", ENCERRADAS):
            if _chave_pergunta(linha['pergunta']) == chave:
                conn.execute('UPDATE pedidos SET atualizado_em = ? WHERE id = ?', (momento, linha['id']))
                return linha['id']
    cur = conn.execute('INSERT INTO pedidos (titulo, agente, situacao, criado_em, atualizado_em, encerrado_em) '
                       'VALUES (?, ?, ?, ?, ?, ?)',
                       (falta, agente, situacao, momento, momento, momento if situacao in ENCERRADAS else None))
    return cur.lastrowid


def _sugestoes_sem_pedido(conn):
    """Sugestões de antes da fila (ou gravadas por uma versão antiga): cada uma vai para um pedido. As que o admin
    já tinha conferido viram pedidos resolvidos, sem aviso para a pessoa (já foram tratadas antes)."""
    linhas = conn.execute('SELECT id, agente, pergunta, falta, criado_em, conferida_em FROM sugestoes '
                          'WHERE pedido_id IS NULL ORDER BY id').fetchall()
    resolvidos = {}
    for s in linhas:
        if s['conferida_em']:
            chave = _chave_pergunta(s['pergunta'])
            if chave not in resolvidos:
                resolvidos[chave] = _pedido_para(conn, s['agente'], s['pergunta'], s['falta'], s['criado_em'], 'resolvido')
            pedido = resolvidos[chave]
            conn.execute('UPDATE sugestoes SET pedido_id = ?, aviso_visto_em = ? WHERE id = ?',
                         (pedido, s['conferida_em'], s['id']))
        else:
            pedido = _pedido_para(conn, s['agente'], s['pergunta'], s['falta'], s['criado_em'])
            conn.execute('UPDATE sugestoes SET pedido_id = ? WHERE id = ?', (pedido, s['id']))


def registrar_sugestao(turno_id, login, agente, pergunta, falta, outro_agente=None):
    """outro_agente: o agente diz que outro agente já responde isso, mas a pessoa não o usa (pedido de acesso)."""
    with _lock, conexao() as conn:
        if conn.execute('SELECT 1 FROM pedidos WHERE teste_turno_id = ?', (turno_id,)).fetchone():
            return  # "Testar de novo" do admin: o resultado aparece no próprio pedido, não abre outro
        momento = agora()
        pedido = _pedido_para(conn, agente, pergunta, falta, momento)
        if outro_agente:  # já chega classificado; não troca o que o admin já tinha escolhido
            conn.execute("UPDATE pedidos SET tipo = 'acesso', agente_resposta = ? WHERE id = ? AND tipo = ''",
                         (outro_agente, pedido))
        conn.execute('INSERT INTO sugestoes (turno_id, login, agente, pergunta, falta, criado_em, pedido_id) '
                     'VALUES (?, ?, ?, ?, ?, ?, ?)', (turno_id, login, agente, pergunta, falta, momento, pedido))


# --- fila de pedidos (tela Uso e custos) ---
def pedidos(limite=80, pedido_id=None):
    """Pedidos abertos primeiro (mais recentes no topo), depois os encerrados; cada um com as perguntas e a
    resposta que o agente deu, e o último "Testar de novo"."""
    with conexao() as conn:
        if pedido_id is None:
            lista = [dict(l) for l in conn.execute(
                f'SELECT * FROM pedidos ORDER BY situacao IN ({_MARCAS_ENCERRADAS}), atualizado_em DESC, id DESC '
                'LIMIT ?', (*ENCERRADAS, limite))]
        else:
            lista = [dict(l) for l in conn.execute('SELECT * FROM pedidos WHERE id = ?', (pedido_id,))]
        if not lista:
            return []
        ids = [p['id'] for p in lista]
        marcas = ','.join('?' * len(ids))
        perguntas = conn.execute(
            'SELECT s.id, s.pedido_id, s.turno_id, s.login, s.agente, s.pergunta, s.falta, s.criado_em, '
            's.aviso_visto_em, t.resposta, t.consultas FROM sugestoes s LEFT JOIN turnos t ON t.id = s.turno_id '
            f'WHERE s.pedido_id IN ({marcas}) ORDER BY s.id', ids).fetchall()
        testes = {l['id']: dict(l) for l in conn.execute(
            'SELECT id, status, resposta, consultas, criado_em FROM turnos WHERE id IN '
            f'(SELECT teste_turno_id FROM pedidos WHERE id IN ({marcas}))', ids)}
        anexos_ = _anexos_por_turno(conn, f'SELECT turno_id FROM sugestoes WHERE pedido_id IN ({marcas})', ids)
    por_pedido = {}
    for s in perguntas:
        por_pedido.setdefault(s['pedido_id'], []).append(
            dict(s) | {'consultas': json.loads(s['consultas'] or '[]'), 'resposta': s['resposta'] or '',
                       'anexos': anexos_.get(s['turno_id'], [])})
    for p in lista:
        p['perguntas'] = por_pedido.get(p['id'], [])
        teste = testes.get(p['teste_turno_id'])
        p['teste'] = teste and teste | {'consultas': json.loads(teste['consultas'] or '[]')}
    return lista


def pedido(pedido_id):
    return next(iter(pedidos(pedido_id=pedido_id)), None)


def alterar_pedido(pedido_id, situacao=None, tipo=None, nota=None, agente_resposta=None):
    """Muda situação, tipo, anotação ou agente que passa a responder. False se o pedido não existe.
    Encerrar grava encerrado_em; reabrir um resolvido faz o aviso valer de novo quando ele for resolvido outra vez."""
    momento = agora()
    with _lock, conexao() as conn:
        atual = conn.execute('SELECT situacao, encerrado_em FROM pedidos WHERE id = ?', (pedido_id,)).fetchone()
        if not atual:
            return False
        campos = {'atualizado_em': momento}
        if situacao is not None and situacao != atual['situacao']:
            campos['situacao'] = situacao
            campos['encerrado_em'] = momento if situacao in ENCERRADAS else None
            if atual['situacao'] == 'resolvido':
                conn.execute('UPDATE sugestoes SET aviso_visto_em = NULL WHERE pedido_id = ? AND origem IS NULL',
                             (pedido_id,))
        if tipo is not None:
            campos['tipo'] = tipo
        if nota is not None:
            campos['nota'] = nota[:MAX_NOTA]
        if agente_resposta is not None:
            campos['agente_resposta'] = agente_resposta or None
        conn.execute(f'UPDATE pedidos SET {", ".join(f"{c} = ?" for c in campos)} WHERE id = ?',
                     [*campos.values(), pedido_id])
    return True


def juntar_pedidos(origem, destino):
    """As perguntas do pedido `origem` passam para `destino` (aberto) e a origem some. False se algum não existe
    ou se o destino já foi encerrado."""
    if origem == destino:
        return False
    with _lock, conexao() as conn:
        achados = conn.execute('SELECT COUNT(*) FROM pedidos WHERE id = ? OR (id = ? AND situacao NOT IN '
                               f'({_MARCAS_ENCERRADAS}))', (origem, destino, *ENCERRADAS)).fetchone()[0]
        if achados != 2:  # destino encerrado: as perguntas movidas receberiam "agora tem resposta" sem ninguém olhar
            return False
        conn.execute('UPDATE sugestoes SET pedido_id = ? WHERE pedido_id = ?', (destino, origem))
        conn.execute('UPDATE avaliacoes SET pedido_id = ? WHERE pedido_id = ?', (destino, origem))
        conn.execute('DELETE FROM pedidos WHERE id = ?', (origem,))
        conn.execute('UPDATE pedidos SET atualizado_em = ? WHERE id = ?', (agora(), destino))
    return True


def marcar_teste(pedido_id, turno_id):
    with conexao() as conn:
        conn.execute('UPDATE pedidos SET teste_turno_id = ? WHERE id = ?', (turno_id, pedido_id))


def avisos(login):
    """Perguntas da pessoa cujo pedido foi resolvido e que ela ainda não viu. As que a aba Análise pôs na fila
    (origem 'analise': perguntas repetidas, que já tiveram resposta) não avisam."""
    with conexao() as conn:
        linhas = conn.execute(
            'SELECT s.id, s.pergunta, s.agente, p.agente_resposta, p.encerrado_em, p.tipo FROM sugestoes s '
            "JOIN pedidos p ON p.id = s.pedido_id WHERE s.login = ? AND p.situacao = 'resolvido' AND s.origem IS NULL "
            'AND s.aviso_visto_em IS NULL ORDER BY s.id DESC', (login,)).fetchall()
    vistas, saida = set(), []
    for l in linhas:  # a mesma pergunta feita duas vezes vira um aviso só
        chave = _chave_pergunta(l['pergunta'])
        if chave not in vistas:
            vistas.add(chave)
            saida.append({'id': l['id'], 'pergunta': l['pergunta'], 'agente': l['agente_resposta'] or l['agente'],
                          'resolvido_em': l['encerrado_em'], 'correcao': l['tipo'] == 'correcao'})
    return saida


def aviso_visto(sugestao_id, login):
    """Marca o aviso (e os da mesma pergunta da pessoa no mesmo pedido) como visto. False se não é dela."""
    with conexao() as conn:
        s = conn.execute('SELECT pedido_id, pergunta FROM sugestoes WHERE id = ? AND login = ?',
                         (sugestao_id, login)).fetchone()
        if not s:
            return False
        momento = agora()
        for outra in conn.execute('SELECT id, pergunta FROM sugestoes WHERE pedido_id = ? AND login = ? '
                                  'AND aviso_visto_em IS NULL', (s['pedido_id'], login)).fetchall():
            if _chave_pergunta(outra['pergunta']) == _chave_pergunta(s['pergunta']):
                conn.execute('UPDATE sugestoes SET aviso_visto_em = ? WHERE id = ?', (momento, outra['id']))
    return True


def marcar_errada(turno_id, login, comentario):
    """A pessoa marcou a resposta como errada (de novo = troca o comentário)."""
    with conexao() as conn:
        # marcada de novo (outro comentário) volta para o admin conferir
        conn.execute('INSERT INTO avaliacoes (turno_id, login, comentario, criado_em) VALUES (?, ?, ?, ?) '
                     'ON CONFLICT (turno_id) DO UPDATE SET comentario = excluded.comentario, conferida_em = NULL, '
                     'pedido_id = CASE WHEN pedido_id IN (SELECT id FROM pedidos WHERE situacao IN '
                     f'({_MARCAS_ENCERRADAS})) THEN NULL ELSE pedido_id END',
                     (turno_id, login, comentario, agora(), *ENCERRADAS))
        conn.execute('UPDATE sugestoes SET falta = ? WHERE turno_id = ? AND pedido_id = '
                     '(SELECT pedido_id FROM avaliacoes WHERE turno_id = ?)',
                     (comentario or _SEM_COMENTARIO, turno_id, turno_id))


_SEM_COMENTARIO = 'Resposta marcada como errada (sem comentário)'


def abrir_correcao(turno_id):
    """O admin manda a resposta errada para a fila de pedidos como correção (tipo 'correcao', em andamento): o
    pedido leva a pergunta, a resposta, as consultas, o comentário e os anexos, e tem Copiar para o Claude Code,
    Testar de novo e o aviso para quem marcou quando for resolvido. A resposta errada fica conferida.
    Já com correção aberta, devolve a mesma. (pedido_id, criado) ou (None, False) se a resposta não está marcada."""
    momento = agora()
    with _lock, conexao() as conn:
        a = conn.execute(
            'SELECT a.login, a.comentario, a.criado_em, a.pedido_id, p.situacao, t.pergunta, c.agente '
            'FROM avaliacoes a JOIN turnos t ON t.id = a.turno_id JOIN conversas c ON c.id = t.conversa_id '
            'LEFT JOIN pedidos p ON p.id = a.pedido_id WHERE a.turno_id = ?', (turno_id,)).fetchone()
        if not a:
            return None, False
        if a['situacao'] and a['situacao'] not in ENCERRADAS:
            return a['pedido_id'], False
        comentario = ' '.join((a['comentario'] or '').split())
        titulo = comentario or _SEM_COMENTARIO
        if len(titulo) > MAX_TITULO_CORRECAO:
            titulo = titulo[:MAX_TITULO_CORRECAO - 1].rstrip() + '…'
        cur = conn.execute("INSERT INTO pedidos (titulo, agente, tipo, situacao, criado_em, atualizado_em) "
                           "VALUES (?, ?, 'correcao', 'andamento', ?, ?)", (titulo, a['agente'], momento, momento))
        pedido_id = cur.lastrowid
        conn.execute('INSERT INTO sugestoes (turno_id, login, agente, pergunta, falta, criado_em, pedido_id) '
                     'VALUES (?, ?, ?, ?, ?, ?, ?)',
                     (turno_id, a['login'], a['agente'], a['pergunta'], a['comentario'] or _SEM_COMENTARIO,
                      a['criado_em'], pedido_id))
        conn.execute('UPDATE avaliacoes SET pedido_id = ?, conferida_em = COALESCE(conferida_em, ?) WHERE turno_id = ?',
                     (pedido_id, momento, turno_id))
    return pedido_id, True


def desmarcar_errada(turno_id, login):
    """Desfaz a marca e devolve os arquivos dos anexos, que saem junto (quem chama apaga do disco)."""
    with conexao() as conn:
        conn.execute('DELETE FROM avaliacoes WHERE turno_id = ? AND login = ?', (turno_id, login))
        arquivos = [l['arquivo'] for l in conn.execute(
            'SELECT arquivo FROM avaliacao_anexos WHERE turno_id = ? AND login = ?', (turno_id, login))]
        conn.execute('DELETE FROM avaliacao_anexos WHERE turno_id = ? AND login = ?', (turno_id, login))
    return arquivos


def anexos_da_avaliacao(turno_id):
    with conexao() as conn:
        return _anexos_por_turno(conn, 'SELECT ?', (turno_id,)).get(turno_id, [])


def correcao_do_turno(turno_id):
    """{correcao, correcao_em}: situação da correção aberta pelo TI para a resposta marcada (None sem correção)."""
    with conexao() as conn:
        l = conn.execute('SELECT p.situacao, p.encerrado_em FROM avaliacoes a JOIN pedidos p ON p.id = a.pedido_id '
                         'WHERE a.turno_id = ?', (turno_id,)).fetchone()
    return {'correcao': l['situacao'] if l else None, 'correcao_em': l['encerrado_em'] if l else None}


def anexos_com_arquivo(turno_id):
    """Anexos do turno com o arquivo no disco (texto do pedido para o Claude Code)."""
    with conexao() as conn:
        return [dict(l) for l in conn.execute('SELECT id, nome, arquivo FROM avaliacao_anexos WHERE turno_id = ? '
                                              'ORDER BY id', (turno_id,))]


def incluir_anexo(turno_id, login, nome, tamanho, arquivo_):
    """Anexo novo numa resposta marcada como errada: volta para o admin conferir."""
    with conexao() as conn:
        cur = conn.execute('INSERT INTO avaliacao_anexos (turno_id, login, nome, tamanho, arquivo, criado_em) '
                           'VALUES (?, ?, ?, ?, ?, ?)', (turno_id, login, nome, tamanho, arquivo_, agora()))
        conn.execute('UPDATE avaliacoes SET conferida_em = NULL WHERE turno_id = ?', (turno_id,))
    return cur.lastrowid


def anexo(anexo_id):
    """Um anexo com o dono do turno (para conferir quem pode abrir). None se não existe."""
    with conexao() as conn:
        linha = conn.execute('SELECT x.id, x.turno_id, x.nome, x.tamanho, x.arquivo, x.criado_em, t.login AS dono '
                             'FROM avaliacao_anexos x JOIN turnos t ON t.id = x.turno_id WHERE x.id = ?',
                             (anexo_id,)).fetchone()
    return dict(linha) if linha else None


def remover_anexo(anexo_id):
    with conexao() as conn:
        conn.execute('DELETE FROM avaliacao_anexos WHERE id = ?', (anexo_id,))


def conferir_errada(turno_id, conferida):
    """O admin marca (ou desmarca) uma resposta errada como conferida. False se o item não existe.
    (As sugestões de consulta não usam mais "conferida": vão para a fila de pedidos.)"""
    with conexao() as conn:
        cur = conn.execute('UPDATE avaliacoes SET conferida_em = ? WHERE turno_id = ?',
                           (agora() if conferida else None, turno_id))
    return cur.rowcount > 0


# --- gasto ---
def _inicio_mes():
    return datetime.now().strftime('%Y-%m-01 00:00:00')


def gasto_mes(login=None):
    with conexao() as conn:
        if login:
            linha = conn.execute('SELECT COALESCE(SUM(custo_usd), 0) FROM uso WHERE criado_em >= ? AND login = ?',
                                 (_inicio_mes(), login)).fetchone()
        else:
            linha = conn.execute('SELECT COALESCE(SUM(custo_usd), 0) FROM uso WHERE criado_em >= ?',
                                 (_inicio_mes(),)).fetchone()
    return float(linha[0])


def gasto_mes_por_usuario():
    """{login: {'perguntas', 'custo'}} do mês, para a lista de usuários."""
    with conexao() as conn:
        linhas = conn.execute('SELECT login, COUNT(DISTINCT turno_id) AS perguntas, SUM(custo_usd) AS custo FROM uso '
                              'WHERE criado_em >= ? GROUP BY login', (_inicio_mes(),)).fetchall()
    return {l['login']: {'perguntas': l['perguntas'], 'custo': float(l['custo'] or 0)} for l in linhas}


def tem_historico(login):
    """True se o login já tem conversas gravadas (de alguém removido): reusar o login mostraria essas conversas
    a outra pessoa."""
    if not arquivo().exists():
        return False
    try:
        with conexao() as conn:
            return conn.execute('SELECT 1 FROM conversas WHERE login = ? LIMIT 1', (login,)).fetchone() is not None
    except sqlite3.OperationalError:  # banco ainda sem as tabelas (linha de comando antes do app subir)
        return False


MES_VALIDO = re.compile(r'^(\d{4})-(0[1-9]|1[0-2])$')


def periodo_mes(mes=None):
    """('AAAA-MM', início, fim) do mês pedido ('AAAA-MM'; None = mês atual), com o fim exclusivo.
    ValueError se o texto não for um mês ou se o mês ainda não chegou."""
    atual = datetime.now().strftime('%Y-%m')
    mes = atual if mes in (None, '') else str(mes)
    m = MES_VALIDO.match(mes)
    if not m or int(m.group(1)) < 2000:
        raise ValueError('Mês inválido: use AAAA-MM.')
    if mes > atual:
        raise ValueError('Esse mês ainda não chegou.')
    ano, numero = int(m.group(1)), int(m.group(2))
    proximo = f'{ano + 1}-01' if numero == 12 else f'{ano}-{numero + 1:02d}'
    return mes, f'{mes}-01 00:00:00', f'{proximo}-01 00:00:00'


def periodo_anterior(mes):
    """(início, fim, inteiro) do mês antes de `mes` para comparar. No mês atual, que ainda não acabou, vai só até o
    mesmo dia e hora do mês anterior (1 a 11/11 contra 1 a 11/12), para a comparação não ficar injusta."""
    ano, numero = int(mes[:4]), int(mes[5:7])
    anterior = f'{ano - 1}-12' if numero == 1 else f'{ano}-{numero - 1:02d}'
    inicio = f'{anterior}-01 00:00:00'
    fim_inteiro = f'{mes}-01 00:00:00'
    agora_ = datetime.now()
    if mes != agora_.strftime('%Y-%m'):
        return inicio, fim_inteiro, True
    ultimo_dia = (datetime.strptime(fim_inteiro[:10], '%Y-%m-%d') - timedelta(days=1)).day
    mesmo = agora_.replace(year=int(anterior[:4]), month=int(anterior[5:]), day=min(agora_.day, ultimo_dia))
    fim = mesmo.isoformat(sep=' ', timespec='seconds')
    return inicio, min(fim, fim_inteiro), False


def totais(inicio, fim, excluir=()):
    """Números de um período para comparar meses: gasto (com scripts), perguntas e pessoas (sem os logins de
    `excluir`, que são scripts) e respostas marcadas como erradas no período."""
    excluir = tuple(excluir)
    fora = f' AND login NOT IN ({",".join("?" * len(excluir))})' if excluir else ''
    with conexao() as conn:
        gasto = conn.execute('SELECT COALESCE(SUM(custo_usd), 0) FROM uso WHERE criado_em >= ? AND criado_em < ?',
                             (inicio, fim)).fetchone()[0]
        pessoas = conn.execute('SELECT COUNT(DISTINCT turno_id), COUNT(DISTINCT login) FROM uso '
                               f'WHERE criado_em >= ? AND criado_em < ?{fora}', (inicio, fim, *excluir)).fetchone()
        erradas = conn.execute('SELECT COUNT(*) FROM avaliacoes WHERE criado_em >= ? AND criado_em < ?',
                               (inicio, fim)).fetchone()[0]
    return {'gasto': round(float(gasto), 4), 'perguntas': pessoas[0], 'pessoas': pessoas[1], 'erradas': erradas}


def resumo_mes(mes=None):
    """Tudo da tela Uso e custos para o mês ('AAAA-MM', padrão o atual): gasto por pessoa, por agente e por dia,
    consultas ao ERP, respostas marcadas como erradas e fila de pedidos (essas duas são de todos os meses: são
    o que falta conferir). As perguntas do mês vêm à parte, filtradas e paginadas, por perguntas()."""
    mes, inicio, fim = periodo_mes(mes)
    with conexao() as conn:
        por_usuario = conn.execute(
            'SELECT login, COUNT(DISTINCT turno_id) AS perguntas, SUM(custo_usd) AS custo, MAX(criado_em) AS ultima '
            'FROM uso WHERE criado_em >= ? AND criado_em < ? GROUP BY login ORDER BY custo DESC', (inicio, fim)).fetchall()
        por_agente = conn.execute(
            'SELECT agente, COUNT(DISTINCT turno_id) AS perguntas, SUM(custo_usd) AS custo FROM uso '
            'WHERE criado_em >= ? AND criado_em < ? GROUP BY agente ORDER BY custo DESC', (inicio, fim)).fetchall()
        por_dia = conn.execute(
            'SELECT substr(criado_em, 1, 10) AS dia, login, COUNT(DISTINCT turno_id) AS perguntas, '
            'SUM(custo_usd) AS custo FROM uso WHERE criado_em >= ? AND criado_em < ? GROUP BY dia, login ORDER BY dia',
            (inicio, fim)).fetchall()
        anterior_inicio = periodo_anterior(mes)[0]
        mes_passado = conn.execute('SELECT COALESCE(SUM(custo_usd), 0) FROM uso WHERE criado_em >= ? AND criado_em < ?',
                                   (anterior_inicio, inicio)).fetchone()[0]
        consultas = conn.execute(
            'SELECT ferramenta, COUNT(*) AS vezes, SUM(1 - ok) AS erros, CAST(AVG(ms) AS INTEGER) AS ms_medio, '
            'MAX(ms) AS ms_max FROM ferramentas WHERE criado_em >= ? AND criado_em < ? AND ferramenta <> ? '
            'GROUP BY ferramenta ORDER BY vezes DESC', (inicio, fim, 'registrar_sugestao')).fetchall()
        erradas = conn.execute(
            'SELECT a.turno_id, a.login, a.comentario, a.criado_em, a.conferida_em, a.pedido_id, '
            'p.situacao AS pedido_situacao, c.agente, t.pergunta, t.resposta, t.consultas FROM avaliacoes a '
            'JOIN turnos t ON t.id = a.turno_id JOIN conversas c ON c.id = t.conversa_id '
            'LEFT JOIN pedidos p ON p.id = a.pedido_id '
            'ORDER BY a.conferida_em IS NOT NULL, a.criado_em DESC LIMIT 60').fetchall()
        anexos_erradas = _anexos_por_turno(conn, 'SELECT turno_id FROM avaliacoes', ())
    return {
        'mes': mes,
        'por_usuario': [dict(l) | {'custo': float(l['custo'] or 0)} for l in por_usuario],
        'por_agente': [dict(l) | {'custo': float(l['custo'] or 0)} for l in por_agente],
        'por_dia': [dict(l) | {'custo': float(l['custo'] or 0)} for l in por_dia],
        'mes_passado': float(mes_passado),
        'consultas': [dict(l) for l in consultas],
        'pedidos': pedidos(),
        'erradas': [dict(l) | {'consultas': json.loads(l['consultas']), 'anexos': anexos_erradas.get(l['turno_id'], [])}
                    for l in erradas],
    }


# --- perguntas do mês (busca, filtros, exportação) e um turno aberto pelo admin ---
def sem_acento(texto):
    """Minúsculas e sem acento, para a busca achar "situação" digitando "situacao"."""
    return ''.join(c for c in unicodedata.normalize('NFD', str(texto or '').casefold())
                   if unicodedata.category(c) != 'Mn')


def _like(termo):
    return '%' + termo.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'


def perguntas(inicio, fim, login=None, excluir=(), agente=None, base=None, busca=None, antes_de=None, limite=15):
    """(lista, total) das perguntas do período, mais novas primeiro. login: só dela; excluir: logins fora (scripts)
    quando não há login; base: só as que consultaram essa base; busca: cada palavra precisa estar na pergunta ou na
    resposta (sem diferenciar acento e maiúscula). antes_de: só turnos com id menor (próxima página; pergunta nova
    que chega no meio não repete linha). total conta tudo do filtro. limite None = todas (exportação)."""
    onde = ['t.criado_em >= ?', 't.criado_em < ?']
    params = [inicio, fim]
    if login:
        onde.append('t.login = ?')
        params.append(login)
    elif excluir:
        onde.append(f't.login NOT IN ({",".join("?" * len(excluir))})')
        params.extend(excluir)
    if agente:
        onde.append('c.agente = ?')
        params.append(agente)
    if base:
        onde.append("EXISTS (SELECT 1 FROM json_each(t.consultas) j WHERE json_extract(j.value, '$.entrada.base') = ?)")
        params.append(base)
    for termo in sem_acento(busca).split()[:8]:
        onde.append("sem_acento(t.pergunta || ' ' || COALESCE(t.resposta, '')) LIKE ? ESCAPE '\\'")
        params.append(_like(termo))
    filtro = ' FROM turnos t JOIN conversas c ON c.id = t.conversa_id WHERE ' + ' AND '.join(onde)
    cursor, extra = '', []
    if antes_de:
        cursor = ' AND t.id < ?'
        extra.append(int(antes_de))
    pagina = '' if limite is None else ' LIMIT ?'
    if limite is not None:
        extra.append(int(limite))
    with conexao() as conn:
        conn.create_function('sem_acento', 1, sem_acento, deterministic=True)
        total = conn.execute('SELECT COUNT(*)' + filtro, params).fetchone()[0]
        linhas = conn.execute(
            'SELECT t.id, t.login, c.agente, t.pergunta, t.resposta, t.status, t.custo_usd, t.criado_em, t.consultas, '
            'EXISTS (SELECT 1 FROM avaliacoes a WHERE a.turno_id = t.id) AS errada'
            + filtro + cursor + ' ORDER BY t.id DESC' + pagina, params + extra).fetchall()
    return [dict(l) | {'consultas': json.loads(l['consultas']), 'errada': bool(l['errada'])} for l in linhas], total


def turno_completo(turno_id):
    """Um turno com tudo para o admin entender a resposta: pergunta e resposta, consultas ao ERP com parâmetros,
    erro e tempo, tokens e custo, avaliação e os turnos da mesma conversa. None se não existe."""
    with conexao() as conn:
        t = conn.execute(
            'SELECT t.id, t.conversa_id, t.login, t.pergunta, t.resposta, t.status, t.custo_usd, t.criado_em, '
            'c.agente, c.titulo FROM turnos t JOIN conversas c ON c.id = t.conversa_id WHERE t.id = ?',
            (turno_id,)).fetchone()
        if not t:
            return None
        ferramentas = conn.execute(
            'SELECT ferramenta, entrada, ok, erro, ms, criado_em FROM ferramentas WHERE turno_id = ? ORDER BY id',
            (turno_id,)).fetchall()
        uso = conn.execute(
            'SELECT COUNT(*) AS chamadas, GROUP_CONCAT(DISTINCT modelo) AS modelos, COALESCE(SUM(entrada), 0) AS entrada, '
            'COALESCE(SUM(cache_gravado), 0) AS cache_gravado, COALESCE(SUM(cache_lido), 0) AS cache_lido, '
            'COALESCE(SUM(saida), 0) AS saida FROM uso WHERE turno_id = ?', (turno_id,)).fetchone()
        avaliacao = conn.execute('SELECT a.comentario, a.criado_em, a.conferida_em, a.pedido_id, '
                                 'p.situacao AS pedido_situacao FROM avaliacoes a '
                                 'LEFT JOIN pedidos p ON p.id = a.pedido_id WHERE a.turno_id = ?',
                                 (turno_id,)).fetchone()
        anexos_ = _anexos_por_turno(conn, 'SELECT ?', (turno_id,)).get(turno_id, [])
        conversa_ = conn.execute(
            'SELECT t.id, t.pergunta, t.status, t.custo_usd, t.criado_em, '
            'EXISTS (SELECT 1 FROM avaliacoes a WHERE a.turno_id = t.id) AS errada '
            'FROM turnos t WHERE t.conversa_id = ? ORDER BY t.id LIMIT 100', (t['conversa_id'],)).fetchall()
    return dict(t) | {
        'consultas': [dict(f) | {'entrada': json.loads(f['entrada']), 'ok': bool(f['ok'])} for f in ferramentas],
        'uso': dict(uso),
        'avaliacao': dict(avaliacao) | {'anexos': anexos_} if avaliacao else None,
        'conversa': [dict(c) | {'errada': bool(c['errada'])} for c in conversa_],
    }


# --- último acesso de cada pessoa (aba Usuários) ---
def registrar_login(login):
    with conexao() as conn:
        conn.execute('INSERT INTO acessos (login, ultimo_login) VALUES (?, ?) '
                     'ON CONFLICT (login) DO UPDATE SET ultimo_login = excluded.ultimo_login', (login, agora()))


def ultimos_acessos():
    """{login: data} do último login ou da última pergunta, o que for mais recente (quem entrou antes de o login
    passar a ser gravado aparece pela última pergunta)."""
    with conexao() as conn:
        linhas = conn.execute(
            'SELECT login, MAX(quando) AS quando FROM (SELECT login, ultimo_login AS quando FROM acessos '
            'UNION ALL SELECT login, MAX(criado_em) FROM turnos GROUP BY login) GROUP BY login').fetchall()
    return {l['login']: l['quando'] for l in linhas}


# --- histórico de ações dos admins (tela Uso e custos, aba Auditoria) ---
_SEGREDO = re.compile(r'senha|hash|token|csrf|secret|segredo|password|chave_api|api_key', re.IGNORECASE)
MAX_DETALHE = 500


def _sem_segredo(valor):
    """Detalhes sem nada que pareça segredo (chaves com senha/hash/token... somem) e com textos curtos."""
    if isinstance(valor, dict):
        return {str(k): _sem_segredo(v) for k, v in valor.items() if not _SEGREDO.search(str(k))}
    if isinstance(valor, (list, tuple, set)):
        return [_sem_segredo(v) for v in list(valor)[:50]]
    if isinstance(valor, str):
        return valor[:MAX_DETALHE]
    if valor is None or isinstance(valor, (bool, int, float)):
        return valor
    return str(valor)[:MAX_DETALHE]


def registrar_acao(login, acao, alvo='', detalhes=None):
    with conexao() as conn:
        conn.execute('INSERT INTO acoes_admin (login, acao, alvo, detalhes, criado_em) VALUES (?, ?, ?, ?, ?)',
                     (login, acao, str(alvo or '')[:200], json.dumps(_sem_segredo(detalhes or {}), ensure_ascii=False),
                      agora()))


def acoes(admin=None, alvo=None, acao=None, inicio=None, fim=None, antes_de=None, limite=50):
    """(lista, total) do histórico, mais novas primeiro, com os filtros; inicio/fim 'AAAA-MM-DD' (fim incluído).
    antes_de: só ids menores (próxima página)."""
    onde, params = [], []
    for coluna, valor in (('login', admin), ('acao', acao)):
        if valor:
            onde.append(f'{coluna} = ?')
            params.append(valor)
    if alvo:
        onde.append("alvo LIKE ? ESCAPE '\\'")
        params.append(_like(alvo.strip().lower()))
    if inicio:
        onde.append('criado_em >= ?')
        params.append(f'{inicio} 00:00:00')
    if fim:
        onde.append('criado_em < ?')
        params.append((datetime.strptime(fim, '%Y-%m-%d') + timedelta(days=1)).strftime('%Y-%m-%d 00:00:00'))
    filtro = (' WHERE ' + ' AND '.join(onde)) if onde else ''
    with conexao() as conn:
        total = conn.execute(f'SELECT COUNT(*) FROM acoes_admin{filtro}', params).fetchone()[0]
        pagina = filtro + (' AND ' if filtro else ' WHERE ') + 'id < ?' if antes_de else filtro
        linhas = conn.execute(f'SELECT * FROM acoes_admin{pagina} ORDER BY id DESC LIMIT ?',
                              params + ([int(antes_de)] if antes_de else []) + [int(limite)]).fetchall()
        admins = [l[0] for l in conn.execute('SELECT DISTINCT login FROM acoes_admin ORDER BY login')]
        tipos = [l[0] for l in conn.execute('SELECT DISTINCT acao FROM acoes_admin ORDER BY acao')]
    return [dict(l) | {'detalhes': json.loads(l['detalhes'] or '{}')} for l in linhas], total, admins, tipos


# --- aviso para todos (faixa no topo do chat) ---
NIVEIS_AVISO = ('info', 'atencao')
MAX_AVISO = 280


def criar_aviso_geral(texto, nivel, valido_ate, login):
    """Troca o aviso em vigor por um novo (o anterior é encerrado). Devolve o id."""
    momento = agora()
    with _lock, conexao() as conn:
        conn.execute('UPDATE avisos_gerais SET encerrado_em = ? WHERE encerrado_em IS NULL', (momento,))
        cur = conn.execute('INSERT INTO avisos_gerais (texto, nivel, valido_ate, criado_por, criado_em) '
                           'VALUES (?, ?, ?, ?, ?)', (texto, nivel, valido_ate, login, momento))
        return cur.lastrowid


def encerrar_aviso_geral():
    """Tira o aviso em vigor antes da validade. False se não havia aviso."""
    with conexao() as conn:
        cur = conn.execute('UPDATE avisos_gerais SET encerrado_em = ? WHERE encerrado_em IS NULL', (agora(),))
    return cur.rowcount > 0


def aviso_geral(incluir_vencido=False):
    """O aviso em vigor (não encerrado e dentro da validade) ou None. incluir_vencido: o último não encerrado,
    mesmo vencido (para o admin ver na tela)."""
    with conexao() as conn:
        linha = conn.execute('SELECT id, texto, nivel, valido_ate, criado_por, criado_em FROM avisos_gerais '
                             'WHERE encerrado_em IS NULL ORDER BY id DESC LIMIT 1').fetchone()
    if not linha or (not incluir_vencido and linha['valido_ate'] <= agora()):
        return None
    return dict(linha) | {'vencido': linha['valido_ate'] <= agora()}


# --- auditoria de consultas (LGPD): quem consultou um documento, uma venda, um produto... ---
def _so_letras_e_numeros(texto):
    return re.sub(r'[^A-Z0-9]', '', sem_acento(texto).upper())


def quem_consultou(termo, inicio, fim, login=None, ferramenta=None, limite=200):
    """(lista, total) das consultas ao ERP do período (inicio/fim 'AAAA-MM-DD', fim incluído) cujos parâmetros têm
    o termo. Compara também sem pontuação e espaço: "PAP-0101" acha "pap0101" e o documento
    com ou sem máscara."""
    compacto = _so_letras_e_numeros(termo)
    fim_exclusivo = (datetime.strptime(fim, '%Y-%m-%d') + timedelta(days=1)).strftime('%Y-%m-%d 00:00:00')
    if not compacto:  # só pontuação: não procura nada (o LIKE com '' acharia tudo)
        return [], 0
    onde = ['f.criado_em >= ?', 'f.criado_em < ?',
            "(sem_acento(f.entrada) LIKE ? ESCAPE '\\' OR compacto(f.entrada) LIKE ? ESCAPE '\\')"]
    params = [f'{inicio} 00:00:00', fim_exclusivo, _like(sem_acento(termo).strip()), _like(compacto)]
    if login:
        onde.append('f.login = ?')
        params.append(login)
    if ferramenta:
        onde.append('f.ferramenta = ?')
        params.append(ferramenta)
    filtro = (' FROM ferramentas f LEFT JOIN turnos t ON t.id = f.turno_id LEFT JOIN conversas c ON c.id = t.conversa_id '
              'WHERE ' + ' AND '.join(onde))
    with conexao() as conn:
        conn.create_function('sem_acento', 1, sem_acento, deterministic=True)
        conn.create_function('compacto', 1, _so_letras_e_numeros, deterministic=True)
        total = conn.execute('SELECT COUNT(*)' + filtro, params).fetchone()[0]
        linhas = conn.execute('SELECT f.id, f.turno_id, f.login, f.ferramenta, f.entrada, f.ok, f.criado_em, c.agente, '
                              't.pergunta' + filtro + ' ORDER BY f.id DESC LIMIT ?', params + [int(limite)]).fetchall()
    return [dict(l) | {'entrada': json.loads(l['entrada'] or '{}'), 'ok': bool(l['ok'])} for l in linhas], total
