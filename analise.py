"""Aba "Análise" da tela Uso e custos (só admin): números para decidir o que melhorar, todos de um período
(início inclusivo, fim exclusivo, no formato de registro.periodo_mes). Agregação no SQLite; o Python só junta os
grupos de perguntas parecidas e monta a resposta.

- mapa_calor: perguntas e custo por dia da semana e hora.
- repetidas: perguntas parecidas agrupadas (chave normalizada + semelhança de palavras), com "virar pedido".
- eficiencia: custo, cache, saída, erradas, erro e tempo de resposta por agente ou por modelo.
- saude_consultas / erros_consulta: série diária, falhas e tempo (média, p95, última semana) de cada consulta ao ERP.
"""
import re
from datetime import datetime, timedelta

import registro

# --- perguntas repetidas ---
# palavras que não mudam o assunto da pergunta (já sem acento); datas por extenso também saem
PALAVRAS_VAZIAS = frozenset('''
a o as os um uma uns umas de da do das dos em na no nas nos num numa por pela pelo pelas pelos para pra pro pras pros
com sem e ou que qual quais quanto quantos quanta quantas quem onde como quando porque pq ate apos sobre entre
me mim meu minha meus minhas seu sua seus suas nosso nossa se ao aos la lo lhe ele ela eles elas eu voce vc voces
foi ser sao esta estao estava esse essa esses essas isso este estes estas isto aquele aquela aquilo ha tem tinha ter
teve ja mais menos muito muita todos todas todo toda tudo cada algum alguma alguns algumas outro outra so tambem
vou vai vamos estou to ta dia
ainda agora entao mas nao sim favor pf pfv por_favor ola oi obrigado obrigada bom boa
mostre mostra mostrar mostrem liste lista listar traga traz trazer quero queria preciso precisava gostaria saber ver
veja informe informar consegue conseguir pode poderia podes faz fazer da dar diga dizer
hoje ontem anteontem amanha agora
janeiro fevereiro marco abril maio junho julho agosto setembro outubro novembro dezembro
jan fev mar abr mai jun jul ago set out nov dez
segunda terca quarta quinta sexta sabado domingo feira
'''.split())
_CNPJ_CPF = re.compile(r'\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b|\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b')
_DATA = re.compile(r'\b\d{1,4}[/.-]\d{1,2}(?:[/.-]\d{2,4})?\b')
_COM_NUMERO = re.compile(r'\S*\d\S*')                       # 4567, pap-0101, 10h, R$ 1.200,00
_PALAVRA = re.compile(r'[a-z]+')
SEMELHANCA = 0.6          # Jaccard mínimo entre as palavras de duas chaves para cair no mesmo grupo
MAX_CHAVES_SEMELHANCA = 3000  # acima disso agrupa só pela chave igual (comparar todas ficaria lento)
MIN_REPETICOES = 2
MAX_GRUPOS = 20
EXEMPLOS = 3
MAX_TURNOS_PEDIDO = 50
MAX_MEMBROS = 50
TITULO_TESTE = 'Teste do pedido %'  # conversas do "Testar de novo" do admin ficam fora das repetidas


def _singular(p):
    return p[:-1] if len(p) > 3 and p.endswith('s') and not p.endswith('ss') else p


def chave_pergunta(pergunta):
    """Assunto da pergunta: minúsculas, sem acento, sem números, datas, códigos, CNPJ/CPF e palavras vazias, plural
    simples no singular e palavras em ordem alfabética ("vendas do produto PAP-0101 hoje" = "produto venda"). None se não
    sobra nada."""
    texto = registro.sem_acento(pergunta)
    for padrao in (_CNPJ_CPF, _DATA, _COM_NUMERO):
        texto = padrao.sub(' ', texto)
    palavras = set()
    for p in _PALAVRA.findall(texto):
        if p in PALAVRAS_VAZIAS:
            continue
        p = _singular(p)
        if len(p) > 1 and p not in PALAVRAS_VAZIAS:
            palavras.add(p)
    return ' '.join(sorted(palavras)) or None


def _jaccard(a, b):
    return len(a & b) / len(a | b) if a and b else 0.0


def agrupar_chaves(contagem):
    """{chave: vezes} -> {chave: chave do grupo}. As chaves mais frequentes viram grupos; cada outra entra no
    primeiro grupo com palavras parecidas o bastante (Jaccard >= SEMELHANCA) ou abre o seu."""
    ordem = sorted(contagem, key=lambda k: (-contagem[k], k))
    if len(ordem) > MAX_CHAVES_SEMELHANCA:
        return {k: k for k in ordem}
    grupos, destino = [], {}
    for chave in ordem:
        palavras = set(chave.split())
        alvo = next((g for g, pg in grupos if _jaccard(palavras, pg) >= SEMELHANCA), None)
        if alvo is None:
            grupos.append((chave, palavras))
            alvo = chave
        destino[chave] = alvo
    return destino


def _filtro_login(excluir, coluna='t.login'):
    excluir = tuple(excluir)
    return (f' AND {coluna} NOT IN ({",".join("?" * len(excluir))})' if excluir else ''), excluir


_DE = ' FROM turnos t JOIN conversas c ON c.id = t.conversa_id'


def _preparar_grupos(conn, inicio, fim, excluir):
    """Registra chave_pergunta() e grupo_pergunta() na conexão e devolve (WHERE, parâmetros) das perguntas do
    período (para usar depois de _DE e de outros JOINs) e o {chave: chave do grupo}."""
    fora, params_fora = _filtro_login(excluir)
    conn.create_function('chave_pergunta', 1, chave_pergunta, deterministic=True)
    onde = f' WHERE t.criado_em >= ? AND t.criado_em < ? AND c.titulo NOT LIKE ?{fora}'
    params = (inicio, fim, TITULO_TESTE, *params_fora)
    contagem = {l[0]: l[1] for l in conn.execute(
        f'SELECT chave_pergunta(t.pergunta) AS chave, COUNT(*){_DE}{onde} GROUP BY chave HAVING chave IS NOT NULL',
        params)}
    destino = agrupar_chaves(contagem)
    conn.create_function('grupo_pergunta', 1, lambda k: destino.get(k) if k else None, deterministic=True)
    return onde, params, destino


def repetidas(inicio, fim, excluir=(), minimo=MIN_REPETICOES, limite=MAX_GRUPOS):
    """Grupos de perguntas parecidas do período que se repetiram pelo menos `minimo` vezes, mais repetidos primeiro:
    chave, vezes, pessoas distintas, agentes, custo somado, primeira e última vez, exemplos (as mais recentes) e o
    pedido aberto da fila que já tem alguma delas (ou None)."""
    with registro.conexao() as conn:
        onde, params, destino = _preparar_grupos(conn, inicio, fim, excluir)
        # pedido aberto da fila em que a pergunta já está (consulta que faltou ou atalho criado antes)
        base = ('SELECT grupo_pergunta(chave_pergunta(t.pergunta)) AS grupo, t.id, t.login, c.agente, t.pergunta, '
                f't.custo_usd, t.criado_em, sp.pedido_id{_DE} LEFT JOIN (SELECT s.turno_id, MAX(s.pedido_id) AS '
                'pedido_id FROM sugestoes s JOIN pedidos p ON p.id = s.pedido_id WHERE p.situacao NOT IN '
                f'({registro._MARCAS_ENCERRADAS}) GROUP BY s.turno_id) sp ON sp.turno_id = t.id{onde}')
        params_base = (*registro.ENCERRADAS, *params)
        grupos = [dict(l) for l in conn.execute(
            f'WITH base AS ({base}) SELECT grupo, COUNT(*) AS vezes, COUNT(DISTINCT login) AS pessoas, '
            'GROUP_CONCAT(DISTINCT agente) AS agentes, SUM(custo_usd) AS custo, MIN(criado_em) AS primeira, '
            'MAX(criado_em) AS ultima, MAX(pedido_id) AS pedido_id FROM base WHERE grupo IS NOT NULL GROUP BY grupo '
            'HAVING COUNT(*) >= ? ORDER BY vezes DESC, custo DESC, grupo LIMIT ?',
            (*params_base, int(minimo), int(limite)))]
        if not grupos:
            return []
        marcas = ','.join('?' * len(grupos))
        exemplos = conn.execute(
            f'WITH base AS ({base}), ord AS (SELECT grupo, id, login, agente, pergunta, criado_em, '
            'ROW_NUMBER() OVER (PARTITION BY grupo ORDER BY id DESC) AS rn FROM base '
            f'WHERE grupo IN ({marcas})) SELECT * FROM ord WHERE rn <= ? ORDER BY grupo, rn',
            (*params_base, *[g['grupo'] for g in grupos], EXEMPLOS)).fetchall()
    por_grupo = {}
    for e in exemplos:
        por_grupo.setdefault(e['grupo'], []).append(
            {k: e[k] for k in ('id', 'login', 'agente', 'pergunta', 'criado_em')})
    for g in grupos:
        g['custo'] = round(float(g['custo'] or 0), 4)
        g['agentes'] = sorted((g['agentes'] or '').split(','))
        g['exemplos'] = por_grupo.get(g['grupo'], [])
        # as chaves do grupo: "virar pedido" usa estas, que não mudam se chegar pergunta nova e o agrupamento mudar
        g['membros'] = sorted(k for k, v in destino.items() if v == g['grupo'])[:MAX_MEMBROS]
    return grupos


def pedido_de_repetidas(inicio, fim, membros, excluir=()):
    """Cria na fila um pedido "atalho / relatório fixo" com as perguntas do período cuja chave está em `membros` (as
    chaves de um grupo de repetidas()), as mais recentes até MAX_TURNOS_PEDIDO. Devolve (pedido_id, novo). Se alguma
    delas já está num pedido aberto da fila, devolve esse (novo=False). None se não se repetem no período.
    As perguntas entram como já vistas: quem perguntou já teve resposta e não recebe o aviso de "agora tem resposta"."""
    with registro._lock, registro.conexao() as conn:
        fora, params_fora = _filtro_login(excluir)
        conn.create_function('chave_pergunta', 1, chave_pergunta, deterministic=True)
        membros = list(dict.fromkeys(str(m) for m in membros))[:MAX_MEMBROS]
        linhas = conn.execute(
            f'SELECT t.id, t.login, c.agente, t.pergunta, t.criado_em{_DE} WHERE t.criado_em >= ? AND t.criado_em < ? '
            f'AND c.titulo NOT LIKE ?{fora} AND chave_pergunta(t.pergunta) IN ({",".join("?" * len(membros))}) '
            'ORDER BY t.id DESC LIMIT ?',
            (inicio, fim, TITULO_TESTE, *params_fora, *membros, MAX_TURNOS_PEDIDO)).fetchall() if membros else []
        if len(linhas) < MIN_REPETICOES:
            return None
        ids = [l['id'] for l in linhas]
        existente = conn.execute(
            'SELECT p.id FROM pedidos p JOIN sugestoes s ON s.pedido_id = p.id WHERE p.situacao NOT IN '
            f'({registro._MARCAS_ENCERRADAS}) AND s.turno_id IN ({",".join("?" * len(ids))}) ORDER BY p.id LIMIT 1',
            (*registro.ENCERRADAS, *ids)).fetchone()
        if existente:
            return existente['id'], False
        agentes = [l['agente'] for l in linhas]
        agente = max(dict.fromkeys(agentes), key=agentes.count)  # o mais usado; empate: o da pergunta mais recente
        exemplo = ' '.join(linhas[0]['pergunta'].split())
        titulo = f'Pergunta repetida {len(linhas)}× no mês: “{exemplo[:120]}{"…" if len(exemplo) > 120 else ""}”'
        momento = registro.agora()
        cur = conn.execute('INSERT INTO pedidos (titulo, agente, tipo, situacao, criado_em, atualizado_em) '
                           "VALUES (?, ?, 'atalho', 'novo', ?, ?)", (titulo, agente, momento, momento))
        pedido_id = cur.lastrowid
        conn.executemany(
            'INSERT INTO sugestoes (turno_id, login, agente, pergunta, falta, criado_em, pedido_id, aviso_visto_em, '
            "origem) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'analise')",
            [(l['id'], l['login'], l['agente'], l['pergunta'], titulo, l['criado_em'], pedido_id, momento)
             for l in reversed(linhas)])
    return pedido_id, True


# --- mapa de calor ---
def mapa_calor(inicio, fim, excluir=()):
    """Perguntas e custo por dia da semana (0 = domingo, como o strftime('%w')) e hora."""
    fora, params_fora = _filtro_login(excluir, 'login')
    with registro.conexao() as conn:
        linhas = conn.execute(
            "SELECT CAST(strftime('%w', criado_em) AS INTEGER) AS dia_semana, "
            "CAST(strftime('%H', criado_em) AS INTEGER) AS hora, COUNT(*) AS perguntas, "
            f'COALESCE(SUM(custo_usd), 0) AS custo FROM turnos WHERE criado_em >= ? AND criado_em < ?{fora} '
            'GROUP BY dia_semana, hora ORDER BY dia_semana, hora', (inicio, fim, *params_fora)).fetchall()
    return [dict(l) | {'custo': round(float(l['custo']), 4)} for l in linhas]


# --- percentis no SQLite ---
def percentis(conn, base_sql, params):
    """{grupo: {'n', 'p50', 'p95'}} de uma consulta que devolve (grupo, valor). Valores nulos ficam fora.
    p50 = mediana (média dos dois do meio quando n é par); p95 = posição ceil(0,95·n) na ordem (com poucos dados é o
    maior ou perto dele: n = 1 a 20 dá a posição n, n-1 só a partir de 21)."""
    sql = (f'WITH base AS ({base_sql}), ord AS (SELECT grupo, valor, ROW_NUMBER() OVER (PARTITION BY grupo ORDER BY '
           'valor) AS rn, COUNT(*) OVER (PARTITION BY grupo) AS n FROM base WHERE valor IS NOT NULL) '
           'SELECT grupo, n, AVG(CASE WHEN rn IN ((n + 1) / 2, (n + 2) / 2) THEN valor END) AS p50, '
           'MAX(CASE WHEN rn = (n * 95 + 99) / 100 THEN valor END) AS p95 FROM ord GROUP BY grupo, n')
    return {l['grupo']: {'n': l['n'], 'p50': l['p50'], 'p95': l['p95']} for l in conn.execute(sql, params)}


# --- eficiência por agente e por modelo ---
_BASE_AGENTE = (
    'SELECT c.agente AS grupo, t.id AS turno_id, t.custo_usd AS custo, t.status, t.duracao_ms, '
    'EXISTS (SELECT 1 FROM avaliacoes a WHERE a.turno_id = t.id) AS errada, '
    'u.entrada, u.gravado, u.lido, u.saida FROM turnos t JOIN conversas c ON c.id = t.conversa_id '
    'LEFT JOIN (SELECT turno_id, SUM(entrada) AS entrada, SUM(cache_gravado) AS gravado, SUM(cache_lido) AS lido, '
    'SUM(saida) AS saida FROM uso WHERE turno_id IN (SELECT id FROM turnos WHERE criado_em >= ? AND criado_em < ?) '
    'GROUP BY turno_id) u ON u.turno_id = t.id '
    "WHERE t.criado_em >= ? AND t.criado_em < ? AND t.status <> 'andando'{fora}")
_BASE_MODELO = (
    'SELECT u.modelo AS grupo, t.id AS turno_id, SUM(u.custo_usd) AS custo, t.status, t.duracao_ms, '
    'EXISTS (SELECT 1 FROM avaliacoes a WHERE a.turno_id = t.id) AS errada, '
    'SUM(u.entrada) AS entrada, SUM(u.cache_gravado) AS gravado, SUM(u.cache_lido) AS lido, SUM(u.saida) AS saida '
    'FROM uso u JOIN turnos t ON t.id = u.turno_id '
    "WHERE t.criado_em >= ? AND t.criado_em < ? AND t.status <> 'andando'{fora} GROUP BY u.modelo, t.id")


def eficiencia(inicio, fim, por='agente', excluir=()):
    """Uma linha por agente (ou modelo) com respostas, custo total, médio e mediano por resposta, % dos tokens de
    entrada lidos do cache, média de tokens de saída, taxa de respostas marcadas como erradas, taxa de turnos com
    erro e tempo de resposta p50/p95 (só turnos com duracao_ms)."""
    fora, params_fora = _filtro_login(excluir)
    if por == 'modelo':
        base, params = _BASE_MODELO.format(fora=fora), (inicio, fim, *params_fora)
    else:
        base, params = _BASE_AGENTE.format(fora=fora), (inicio, fim, inicio, fim, *params_fora)
    with registro.conexao() as conn:
        linhas = conn.execute(
            f'WITH base AS ({base}) SELECT grupo, COUNT(*) AS respostas, SUM(custo) AS custo_total, '
            'AVG(custo) AS custo_medio, SUM(lido) * 1.0 / NULLIF(SUM(entrada + gravado + lido), 0) AS cache, '
            "AVG(saida) AS saida_media, AVG(errada) AS taxa_errada, AVG(status = 'erro') AS taxa_erro, "
            'COUNT(duracao_ms) AS com_duracao FROM base GROUP BY grupo ORDER BY custo_total DESC', params).fetchall()
        custos = percentis(conn, f'SELECT grupo, custo AS valor FROM ({base})', params)
        tempos = percentis(conn, f'SELECT grupo, duracao_ms AS valor FROM ({base})', params)
    saida = []
    for l in linhas:
        t = tempos.get(l['grupo']) or {}
        saida.append({
            'grupo': l['grupo'], 'respostas': l['respostas'], 'custo_total': round(float(l['custo_total'] or 0), 4),
            'custo_medio': round(float(l['custo_medio'] or 0), 5),
            'custo_mediano': round(float((custos.get(l['grupo']) or {}).get('p50') or 0), 5),
            'cache': None if l['cache'] is None else round(l['cache'], 4),
            'saida_media': None if l['saida_media'] is None else round(l['saida_media']),
            'taxa_errada': round(l['taxa_errada'] or 0, 4), 'taxa_erro': round(l['taxa_erro'] or 0, 4),
            'com_duracao': l['com_duracao'],
            'tempo_p50': None if t.get('p50') is None else int(t['p50']),
            'tempo_p95': None if t.get('p95') is None else int(t['p95']),
        })
    return saida


def duracao_info(inicio, fim, excluir=()):
    """Quantos turnos do período têm o tempo gravado e desde quando o painel grava (turnos antigos ficam fora)."""
    fora, params_fora = _filtro_login(excluir, 'login')
    with registro.conexao() as conn:
        com, sem = conn.execute(
            'SELECT COUNT(duracao_ms), COUNT(*) - COUNT(duracao_ms) FROM turnos WHERE criado_em >= ? AND criado_em < ? '
            f"AND status <> 'andando'{fora}", (inicio, fim, *params_fora)).fetchone()
        desde = conn.execute('SELECT MIN(criado_em) FROM turnos WHERE duracao_ms IS NOT NULL').fetchone()[0]
    return {'com_duracao': com, 'sem_duracao': sem, 'medido_desde': desde}


# --- saúde das consultas ao ERP ---
FERRAMENTA_SUGESTAO = 'registrar_sugestao'
DIAS_SEMANA = 7
FATOR_LENTA = 1.5          # última semana acima de 1,5x a média do mês = destaque
MIN_SEMANA = 3             # com menos chamadas na semana a média ainda é ruído


def _inicio_semana(fim):
    """Começo dos últimos 7 dias do período: até agora no mês atual, até o fim nos meses fechados."""
    limite = min(datetime.now(), datetime.fromisoformat(fim))
    return (limite - timedelta(days=DIAS_SEMANA)).isoformat(sep=' ', timespec='seconds')


def saude_consultas(inicio, fim):
    """{ferramenta: {'serie': [{dia, vezes, erros, ms}], 'p95', 'ms_semana', 'vezes_semana', 'lenta_semana'}}."""
    semana = _inicio_semana(fim)
    filtro = 'FROM ferramentas WHERE criado_em >= ? AND criado_em < ? AND ferramenta <> ?'
    params = (inicio, fim, FERRAMENTA_SUGESTAO)
    with registro.conexao() as conn:
        dias = conn.execute(
            'SELECT ferramenta, substr(criado_em, 1, 10) AS dia, COUNT(*) AS vezes, SUM(1 - ok) AS erros, '
            f'CAST(AVG(ms) AS INTEGER) AS ms {filtro} GROUP BY ferramenta, dia ORDER BY ferramenta, dia', params).fetchall()
        resumo = conn.execute(
            'SELECT ferramenta, AVG(ms) AS ms_medio, AVG(CASE WHEN criado_em >= ? THEN ms END) AS ms_semana, '
            f'SUM(criado_em >= ?) AS vezes_semana {filtro} GROUP BY ferramenta', (semana, semana, *params)).fetchall()
        p95 = percentis(conn, f'SELECT ferramenta AS grupo, ms AS valor {filtro}', params)
    saida = {}
    for l in resumo:
        ms_semana = None if l['ms_semana'] is None else int(l['ms_semana'])
        saida[l['ferramenta']] = {
            'serie': [], 'p95': (p95.get(l['ferramenta']) or {}).get('p95'),
            'ms_semana': ms_semana, 'vezes_semana': l['vezes_semana'] or 0,
            'lenta_semana': bool(ms_semana is not None and (l['vezes_semana'] or 0) >= MIN_SEMANA
                                 and l['ms_medio'] and ms_semana > FATOR_LENTA * l['ms_medio']),
            'fator_semana': round(ms_semana / l['ms_medio'], 2) if ms_semana is not None and l['ms_medio'] else None,
        }
    for d in dias:
        saida[d['ferramenta']]['serie'].append({'dia': d['dia'], 'vezes': d['vezes'], 'erros': d['erros'], 'ms': d['ms']})
    return saida, semana


def erros_consulta(ferramenta, inicio, fim, limite=30):
    """As falhas mais recentes de uma consulta no período (texto do erro, quando, quem, parâmetros, a pergunta) e as
    chamadas mais lentas, para o admin achar a causa."""
    with registro.conexao() as conn:
        campos = ('SELECT f.id, f.turno_id, f.login, f.erro, f.ok, f.ms, f.criado_em, f.entrada, t.pergunta '
                  'FROM ferramentas f LEFT JOIN turnos t ON t.id = f.turno_id '
                  'WHERE f.ferramenta = ? AND f.criado_em >= ? AND f.criado_em < ?')
        erros = conn.execute(campos + ' AND f.ok = 0 ORDER BY f.id DESC LIMIT ?',
                             (ferramenta, inicio, fim, int(limite))).fetchall()
        lentas = conn.execute(campos + ' ORDER BY f.ms DESC, f.id DESC LIMIT 5', (ferramenta, inicio, fim)).fetchall()
        vezes, falhas = conn.execute('SELECT COUNT(*), COALESCE(SUM(1 - ok), 0) FROM ferramentas WHERE ferramenta = ? '
                                     'AND criado_em >= ? AND criado_em < ?', (ferramenta, inicio, fim)).fetchone()
    return {'vezes': vezes, 'falhas': falhas, 'erros': [dict(l) for l in erros], 'lentas': [dict(l) for l in lentas]}
