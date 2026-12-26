"""Leitura do banco do ERP para as ferramentas dos agentes. Único arquivo do app que conecta no banco.

O esquema (tabelas, colunas e regras) é fictício, criado para esta versão pública: ver sql/esquema-exemplo.sql.

A garantia de "só leitura" não depende só da permissão do login; é também deste módulo:

- Toda consulta é uma constante _SQL_* deste arquivo, registrada em CONSULTAS. tests/test_banco.py confere que
  todas são SELECT e não têm comando de escrita. O agente (o modelo) nunca escreve SQL: escolhe uma ferramenta e
  os valores entram só como parâmetro (?), nunca concatenados.
- Conexão curta (abre, lê, fecha), autocommit, READ UNCOMMITTED, timeout de login e de consulta e
  APP=painel-agentes (aparece para quem administra o banco). No máximo MAX_LINHAS linhas por consulta.
- A consulta das vendas em andamento é a mais pesada: é lida inteira no máximo uma vez a cada CACHE_VENDAS
  segundos, só quando alguém pergunta, e as ferramentas filtram a cópia guardada na memória.
- Várias bases (ver bases.py): o mesmo servidor e o mesmo login, trocando só o DATABASE da conexão. A base de cada
  consulta vem de usando(base), que o agente abre em volta de cada ferramenta.

O SQL usa só o que o SQL Server e o SQLite têm em comum. Com DB_SQLITE_PASTA, as bases são arquivos SQLite abertos
em modo só leitura (é o que a demonstração e os testes usam); sem ela, SQL Server por ODBC.
Valores de parâmetros e credenciais nunca vão para o log nem para a tela.
"""
import contextlib
import contextvars
import logging
import os
import sqlite3
import threading
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import bases

try:
    import pyodbc
except ImportError:  # sem a dependência, a ferramenta devolve o erro
    pyodbc = None

log = logging.getLogger('painel.banco')

TIMEOUT_LOGIN = 10
TIMEOUT_CONSULTA = 20
TIMEOUT_VENDAS = 60
CACHE_VENDAS = 180  # segundos
MAX_LINHAS = 2000
APP = 'painel-agentes'

# Todas as vendas que ainda não foram entregues nem canceladas, com o valor somado dos itens.
_SQL_VENDAS_EM_ANDAMENTO = """
SELECT v.numero, c.nome AS cliente, c.cidade, c.uf, v.criado_em, v.prometido_para, v.situacao,
       SUM(i.quantidade * i.preco_unitario) AS valor
FROM vendas v
INNER JOIN clientes c ON c.id = v.cliente_id
INNER JOIN venda_itens i ON i.venda_id = v.id
WHERE v.situacao IN ('ABERTO', 'SEPARACAO', 'DESPACHADO')
GROUP BY v.numero, c.nome, c.cidade, c.uf, v.criado_em, v.prometido_para, v.situacao
ORDER BY v.prometido_para, v.numero
"""

_SQL_VENDA = """
SELECT v.numero, c.nome AS cliente, c.cidade, c.uf, v.criado_em, v.prometido_para, v.situacao
FROM vendas v
INNER JOIN clientes c ON c.id = v.cliente_id
WHERE v.numero = ?
"""

_SQL_ITENS_DA_VENDA = """
SELECT p.sku, p.descricao, i.quantidade, i.preco_unitario
FROM venda_itens i
INNER JOIN vendas v ON v.id = i.venda_id
INNER JOIN produtos p ON p.id = i.produto_id
WHERE v.numero = ?
ORDER BY p.sku
"""

_SQL_ESTOQUE = """
SELECT p.sku, p.descricao, p.estoque_minimo, e.deposito, e.quantidade, e.atualizado_em
FROM produtos p
INNER JOIN estoque e ON e.produto_id = p.id
WHERE p.sku = ? OR p.descricao_busca LIKE ?
ORDER BY p.sku, e.deposito
"""

_SQL_ABAIXO_DO_MINIMO = """
SELECT p.sku, p.descricao, p.estoque_minimo, SUM(e.quantidade) AS quantidade
FROM produtos p
INNER JOIN estoque e ON e.produto_id = p.id
GROUP BY p.sku, p.descricao, p.estoque_minimo
HAVING SUM(e.quantidade) < p.estoque_minimo
ORDER BY p.sku
"""

_SQL_CLIENTES = """
SELECT c.id AS codigo, c.nome, c.documento, c.cidade, c.uf, c.ativo
FROM clientes c
WHERE c.nome_busca LIKE ? OR c.documento = ?
ORDER BY c.nome
"""

# Cobrança em aberto = sem data de pagamento. Cliente 0 = todos.
_SQL_COBRANCAS_EM_ABERTO = """
SELECT b.numero, c.id AS codigo_cliente, c.nome AS cliente, b.emitida_em, b.vence_em, b.valor
FROM cobrancas b
INNER JOIN clientes c ON c.id = b.cliente_id
WHERE b.paga_em IS NULL AND (? = 0 OR b.cliente_id = ?)
ORDER BY b.vence_em, b.numero
"""

_SQL_COBRANCAS_RECEBIDAS = """
SELECT b.numero, c.nome AS cliente, b.vence_em, b.paga_em, b.valor
FROM cobrancas b
INNER JOIN clientes c ON c.id = b.cliente_id
WHERE b.paga_em >= ? AND b.paga_em < ?
ORDER BY b.paga_em, b.numero
"""

_SQL_DESPESAS_A_PAGAR = """
SELECT d.fornecedor, d.categoria, d.vence_em, d.valor
FROM despesas d
WHERE d.paga_em IS NULL AND d.vence_em < ?
ORDER BY d.vence_em, d.fornecedor
"""

_SQL_VENDAS_DO_PERIODO = """
SELECT c.nome AS cliente, COUNT(DISTINCT v.id) AS vendas, SUM(i.quantidade * i.preco_unitario) AS valor
FROM vendas v
INNER JOIN clientes c ON c.id = v.cliente_id
INNER JOIN venda_itens i ON i.venda_id = v.id
WHERE v.situacao <> 'CANCELADO' AND v.criado_em >= ? AND v.criado_em < ?
GROUP BY c.nome
ORDER BY valor DESC
"""

CONSULTAS = {
    'vendas_em_andamento': _SQL_VENDAS_EM_ANDAMENTO,
    'venda': _SQL_VENDA,
    'itens_da_venda': _SQL_ITENS_DA_VENDA,
    'estoque': _SQL_ESTOQUE,
    'abaixo_do_minimo': _SQL_ABAIXO_DO_MINIMO,
    'clientes': _SQL_CLIENTES,
    'cobrancas_em_aberto': _SQL_COBRANCAS_EM_ABERTO,
    'cobrancas_recebidas': _SQL_COBRANCAS_RECEBIDAS,
    'despesas_a_pagar': _SQL_DESPESAS_A_PAGAR,
    'vendas_do_periodo': _SQL_VENDAS_DO_PERIODO,
}


class ErroBanco(Exception):
    """Falha de conexão ou de consulta, com uma mensagem que pode ir para a tela."""


_base = contextvars.ContextVar('base_do_erp', default=None)


@contextlib.contextmanager
def usando(base):
    """As consultas dentro do bloco vão para a base `base` (nome de bases.configuradas())."""
    marca = _base.set(bases.normalizar(base))
    try:
        yield
    finally:
        _base.reset(marca)


def base_atual():
    return _base.get() or bases.principal()


def _database():
    configuradas = bases.configuradas()
    nome = base_atual()
    if nome not in configuradas:
        raise ErroBanco(f'A base {nome} não está configurada no painel.')
    return configuradas[nome]


def _conn_str():
    driver = os.environ.get('DB_DRIVER') or '{ODBC Driver 17 for SQL Server}'
    server = os.environ.get('DB_SERVER') or 'localhost'
    database = _database()
    if (os.environ.get('DB_TRUSTED_CONNECTION') or 'no').strip().lower() in ('yes', 'sim', '1', 'true'):
        credencial = 'Trusted_Connection=yes'
    else:
        credencial = f"UID={os.environ.get('DB_USERNAME', '')};PWD={os.environ.get('DB_PASSWORD', '')}"
    return f'DRIVER={driver};SERVER={server};DATABASE={database};{credencial};APP={APP}'


def _abrir_sqlite(pasta):
    arquivo = Path(pasta) / f'{_database()}.db'
    if not arquivo.is_file():
        raise sqlite3.OperationalError('arquivo da base não encontrado')
    conn = sqlite3.connect(f'{arquivo.resolve().as_uri()}?mode=ro', uri=True, timeout=TIMEOUT_LOGIN)
    conn.execute('PRAGMA query_only = ON')
    return conn


def _abrir(timeout):
    pasta = os.environ.get('DB_SQLITE_PASTA')
    if pasta:
        return _abrir_sqlite(pasta)
    if pyodbc is None:
        raise ErroBanco('O pyodbc não está instalado neste servidor.')
    conn = pyodbc.connect(_conn_str(), timeout=TIMEOUT_LOGIN, autocommit=True)
    conn.timeout = timeout
    conn.execute('SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED')
    return conn


def _valor(v):
    """Valor do banco em algo que vira JSON (datas em ISO, sem espaços sobrando)."""
    if isinstance(v, datetime):
        return v.isoformat(sep=' ', timespec='minutes')
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, str):
        return v.strip()
    return v


_ERROS = (sqlite3.Error,) + ((pyodbc.Error,) if pyodbc else ())


def consultar(nome, parametros=(), timeout=TIMEOUT_CONSULTA):
    """Roda a consulta registrada `nome` e devolve uma lista de dicionários (no máximo MAX_LINHAS)."""
    sql = CONSULTAS[nome]
    inicio = time.monotonic()
    base = bases.exibir(base_atual())
    try:
        conn = _abrir(timeout)
    except _ERROS as erro:
        log.error('Sem conexão com o banco (base %s): %s', base, type(erro).__name__)
        raise ErroBanco(f'Não consegui conectar no banco do ERP (base {base}) agora.') from None
    try:
        cursor = conn.cursor()
        try:
            cursor.execute(sql, list(parametros))
            colunas = [c[0] for c in cursor.description]
            linhas = [dict(zip(colunas, (_valor(v) for v in linha))) for linha in cursor.fetchmany(MAX_LINHAS)]
        finally:
            cursor.close()
    except _ERROS as erro:
        if '(208)' in str(erro) or 'no such table' in str(erro):  # tabela que não existe nesta base
            log.warning('Consulta %s: tabela inexistente na base %s', nome, base)
            raise ErroBanco(f'Essa informação não existe na base {base}.') from None
        log.error('Consulta %s falhou na base %s: %s', nome, base, type(erro).__name__)
        raise ErroBanco('A consulta ao banco do ERP falhou ou demorou demais.') from None
    finally:
        conn.close()
    log.info('Consulta %s (%s): %d linhas em %.1f s', nome, base, len(linhas), time.monotonic() - inicio)
    return linhas


# --- cópia das vendas em andamento (uma por base) ---
_copias = {}
_copias_lock = threading.Lock()


def vendas_em_andamento():
    """(linhas, lida_em) das vendas em andamento da base atual, lidas no máximo uma vez a cada CACHE_VENDAS segundos."""
    with _copias_lock:  # um pedido lê e os outros esperam a mesma leitura
        copia = _copias.setdefault(base_atual(), {'quando': 0.0, 'linhas': None, 'lida_em': None})
        if copia['linhas'] is None or time.monotonic() - copia['quando'] > CACHE_VENDAS:
            copia['linhas'] = consultar('vendas_em_andamento', timeout=TIMEOUT_VENDAS)
            copia['quando'] = time.monotonic()
            copia['lida_em'] = datetime.now().isoformat(sep=' ', timespec='minutes')
        return copia['linhas'], copia['lida_em']


def limpar_cache():
    with _copias_lock:
        _copias.clear()
