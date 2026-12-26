"""Ferramentas dos agentes sobre as bases fictícias: contas conferidas direto no SQLite, entradas inválidas e limites."""
import sqlite3
from datetime import date, timedelta

import pytest

import ferramentas_financeiro as fin
import ferramentas_vendas as ven
from test_banco import bases_demo  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures('bases_demo')


@pytest.fixture
def sql(bases_demo):  # noqa: F811
    conn = sqlite3.connect(bases_demo / 'demo_matriz.db')
    yield lambda texto, *p: conn.execute(texto, p).fetchone()
    conn.close()


def ok(modulo, nome, entrada=None):
    resultado, erro = modulo.executar(nome, entrada or {})
    assert erro is None, erro
    return resultado


@pytest.mark.parametrize('modulo', [ven, fin])
def test_definicoes_executores_e_rotulos_batem(modulo):
    assert modulo.NOMES == set(modulo.EXECUTORES) == set(modulo.ROTULOS)
    assert all(d['input_schema']['additionalProperties'] is False for d in modulo.DEFINICOES)


def test_localizar_venda(sql):
    numero, situacao = sql('SELECT numero, situacao FROM vendas WHERE id = 1')
    r = ok(ven, 'localizar_venda', {'numero': numero})
    total = sql('SELECT SUM(quantidade * preco_unitario) FROM venda_itens WHERE venda_id = 1')[0]
    assert r['encontrada'] and r['situacao'] == situacao and r['valor'] == pytest.approx(total)
    assert ok(ven, 'localizar_venda', {'numero': 99999}) == {'encontrada': False, 'numero': 99999}


def test_vendas_atrasadas(sql):
    r = ok(ven, 'vendas_atrasadas')
    esperado = sql("SELECT COUNT(*) FROM vendas WHERE situacao NOT IN ('ENTREGUE', 'CANCELADO') AND prometido_para < ?",
                   date.today().isoformat())[0]
    assert r['atrasadas'] == esperado >= 1
    atrasos = [l['dias_de_atraso'] for l in r['lista']]
    assert atrasos == sorted(atrasos, reverse=True) and min(atrasos) >= 1


def test_vendas_por_situacao_soma_e_filtra():
    tudo = ok(ven, 'vendas_por_situacao')
    assert tudo['total'] == sum(s['vendas'] for s in tudo['situacoes']) and 'lista' not in tudo
    separacao = ok(ven, 'vendas_por_situacao', {'situacao': 'SEPARACAO'})
    assert separacao['total'] and {l['situacao'] for l in separacao['lista']} == {'SEPARACAO'}


def test_estoque_por_codigo_por_nome_sem_acento_e_minimo():
    assert ok(ven, 'estoque_do_produto', {'produto': 'pap-0101'})['lista'][0]['total'] == 128
    assert ok(ven, 'estoque_do_produto', {'produto': 'UNIVERSITARIO'})['lista'][0]['sku'] == 'CAD-0301'
    faltam = ok(ven, 'produtos_abaixo_do_minimo')
    assert {l['sku'] for l in faltam['lista']} == {'CAN-0201', 'TON-0501'}
    assert all(l['falta'] == l['estoque_minimo'] - l['quantidade'] > 0 for l in faltam['lista'])


def test_cobrancas(sql):
    hoje = date.today().isoformat()
    r = ok(fin, 'cobrancas_em_aberto')
    assert (r['em_aberto'], r['vencidas']) == sql(
        'SELECT COUNT(*), SUM(vence_em < ?) FROM cobrancas WHERE paga_em IS NULL', hoje)
    assert r['valor_vencido'] <= r['valor_em_aberto']
    codigo = ok(fin, 'buscar_cliente', {'busca': 'aurora'})['lista'][0]['codigo']
    um = ok(fin, 'cobrancas_em_aberto', {'codigo_cliente': codigo})
    assert {l['cliente'] for l in um['lista']} <= {'Papelaria Aurora'}
    de = (date.today() - timedelta(days=30)).isoformat()
    recebido = ok(fin, 'cobrancas_recebidas', {'de': de, 'ate': hoje})
    assert recebido['valor_recebido'] == pytest.approx(
        sql('SELECT SUM(valor) FROM cobrancas WHERE paga_em BETWEEN ? AND ?', de, hoje)[0])


def test_despesas_e_vendas_do_periodo(sql):
    r = ok(fin, 'despesas_a_pagar', {'dias': 7})
    assert r['valor_total'] == pytest.approx(sum(r['por_categoria'].values())) and r['despesas']
    de, ate = (date.today() - timedelta(days=60)).isoformat(), date.today().isoformat()
    v = ok(fin, 'vendas_do_periodo', {'de': de, 'ate': ate})
    assert v['vendas'] == sql("SELECT COUNT(*) FROM vendas WHERE situacao <> 'CANCELADO'")[0]


@pytest.mark.parametrize('modulo, nome, entrada, trecho', [
    (ven, 'localizar_venda', {'numero': "1; DROP TABLE vendas"}, 'número inteiro'),
    (ven, 'localizar_venda', {'numero': True}, 'número inteiro'),
    (ven, 'vendas_por_situacao', {'situacao': 'ENTREGUE'}, 'precisa ser uma de'),
    (ven, 'estoque_do_produto', {'produto': 'x' * 61}, 'texto de'),
    (ven, 'produtos_abaixo_do_minimo', {'sql': 'SELECT 1'}, 'Campo desconhecido'),
    (fin, 'vendas_do_periodo', {'de': '2026-02-30', 'ate': '2026-03-01'}, 'data AAAA-MM-DD'),
    (fin, 'vendas_do_periodo', {'de': '2026-03-02', 'ate': '2026-03-01'}, 'depois'),
    (fin, 'vendas_do_periodo', {'de': '2024-01-01', 'ate': '2026-03-01'}, 'no máximo'),
    (fin, 'consulta_livre', {}, 'desconhecida'),
])
def test_entrada_invalida_vira_mensagem(modulo, nome, entrada, trecho):
    resultado, erro = modulo.executar(nome, entrada)
    assert resultado is None and trecho in erro


def test_erro_inesperado_nao_vaza(monkeypatch):
    def quebra(entrada):
        raise RuntimeError('detalhe interno')
    monkeypatch.setitem(ven.EXECUTORES, 'localizar_venda', quebra)
    assert 'detalhe interno' not in ven.executar('localizar_venda', {})[1]


def test_curinga_do_modelo_nao_passa():
    # só curinga listaria o cadastro inteiro; no meio do termo, vira espaço
    assert 'pelo menos 2' in ven.executar('buscar_cliente', {'busca': '%%%'})[1]
    assert ok(ven, 'buscar_cliente', {'busca': '%aurora_'})['encontrados'] == 1
    assert ok(ven, 'buscar_cliente', {'busca': 'a%rora'})['encontrados'] == 0
