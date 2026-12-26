"""Tela admin (Uso e custos): mês escolhido, comparação com o mês anterior, perguntas filtradas, turno aberto pelo
admin, exportação CSV e último acesso."""
import csv
import io
import json
from datetime import datetime

import pytest
from werkzeug.security import generate_password_hash

import registro


@pytest.fixture
def app_(ambiente):
    (ambiente / 'usuarios.json').write_text(json.dumps({'usuarios': [
        {'login': 'ana', 'nome': 'Ana', 'ativo': True, 'admin': False, 'senha_hash': generate_password_hash('senha-da-ana-123')},
        {'login': 'ti', 'nome': 'TI', 'ativo': True, 'admin': True, 'senha_hash': generate_password_hash('senha-do-ti-1234')},
    ]}), encoding='utf-8')
    import app as modulo
    modulo.app.config['TESTING'] = True
    modulo._falhas.clear()
    return modulo


def entrar(app_, login, senha):
    c = app_.app.test_client()
    c.get('/login')
    with c.session_transaction() as s:
        csrf = s['csrf']
    c.post('/login', data={'usuario': login, 'senha': senha, 'csrf': csrf})
    return c


def admin(app_):
    return entrar(app_, 'ti', 'senha-do-ti-1234')


def turno(login, pergunta, quando=None, agente='vendas', resposta='ok', consultas=(), saida=50_000, conversa=None):
    """Turno fechado com custo (50 mil tokens de saída = US$ 1) e, se pedido, com data própria."""
    conversa = conversa or registro.criar_conversa(login, agente, pergunta[:80])
    t = registro.abrir_turno(conversa, login, pergunta)
    registro.registrar_uso(t, login, agente, 'claude-opus-5-5', 0, 0, 0, saida)
    registro.fechar_turno(t, conversa, 'ok', resposta, list(consultas), [])
    if quando:
        with registro.conexao() as conn:
            conn.execute('UPDATE turnos SET criado_em = ? WHERE id = ?', (quando, t))
            conn.execute('UPDATE uso SET criado_em = ? WHERE turno_id = ?', (quando, t))
    return t


def mes_atual():
    return datetime.now().strftime('%Y-%m')


def mes_antes(mes, n=1):
    ano, m = int(mes[:4]), int(mes[5:]) - n
    while m < 1:
        ano, m = ano - 1, m + 12
    return f'{ano}-{m:02d}'


# --- período ---
def test_periodo_mes_valida():
    assert registro.periodo_mes('2026-02') == ('2026-02', '2026-02-01 00:00:00', '2026-03-01 00:00:00')
    assert registro.periodo_mes('2025-12')[2] == '2026-01-01 00:00:00'
    assert registro.periodo_mes(None)[0] == mes_atual()
    for ruim in ('2026-13', '26-01', '2026-1', 'abc', '1999-05', "2026-01'; drop"):
        with pytest.raises(ValueError):
            registro.periodo_mes(ruim)
    with pytest.raises(ValueError):
        registro.periodo_mes('2999-01')


def test_periodo_anterior_no_mes_atual_vai_ate_o_mesmo_dia():
    inicio, fim, inteiro = registro.periodo_anterior(mes_atual())
    assert not inteiro and inicio == f'{mes_antes(mes_atual())}-01 00:00:00'
    assert fim[:7] == mes_antes(mes_atual()) or fim == f'{mes_atual()}-01 00:00:00'
    assert registro.periodo_anterior('2026-03') == ('2026-02-01 00:00:00', '2026-03-01 00:00:00', True)
    assert registro.periodo_anterior('2026-01')[0] == '2025-12-01 00:00:00'


# --- /api/uso com ?mes ---
def test_uso_de_um_mes_fechado(app_):
    passado = mes_antes(mes_atual())
    turno('ana', 'pergunta antiga', f'{passado}-10 09:00:00')
    turno('ana', 'pergunta de hoje')
    c = admin(app_)
    d = c.get(f'/api/uso?mes={passado}').get_json()
    assert d['mes'] == passado and d['mes_atual'] is False and d['previsao'] is None
    assert d['gasto_mes'] == 1 and [l['dia'] for l in d['por_dia']] == [f'{passado}-10']
    assert d['comparacao']['anterior_inteiro'] is True
    assert d['comparacao']['atual'] == {'gasto': 1.0, 'perguntas': 1, 'pessoas': 1, 'erradas': 0}
    assert d['comparacao']['anterior']['perguntas'] == 0
    atual = c.get('/api/uso').get_json()
    assert atual['mes_atual'] is True and atual['previsao'] and atual['gasto_mes'] == 1
    assert atual['mes_passado'] == 1


def test_uso_mes_invalido_ou_futuro(app_):
    c = admin(app_)
    for ruim in ('2026-13', 'x', '2999-01'):
        r = c.get(f'/api/uso?mes={ruim}')
        assert r.status_code == 400 and 'erro' in r.get_json()
    assert entrar(app_, 'ana', 'senha-da-ana-123').get('/api/uso?mes=2026-01').status_code == 403


def test_comparacao_do_mes_atual_corta_no_mesmo_dia(app_):
    hoje = datetime.now()
    anterior = mes_antes(mes_atual())
    turno('ana', 'no começo do mês passado', f'{anterior}-01 00:00:01')
    if hoje.day < 28:  # depois do mesmo dia no mês passado: fica fora da comparação
        turno('ana', 'no fim do mês passado', f'{anterior}-28 23:00:00')
    turno('ana', 'hoje', saida=100_000)
    turno('comparacao', 'script', saida=50_000)
    d = admin(app_).get('/api/uso').get_json()['comparacao']
    assert d['anterior_inteiro'] is False
    assert d['anterior']['perguntas'] == 1 and d['anterior']['gasto'] == 1
    assert d['atual'] == {'gasto': 3.0, 'perguntas': 1, 'pessoas': 1, 'erradas': 0}   # script: gasto sim, pessoa não


# --- perguntas do mês ---
def test_perguntas_filtros_busca_e_paginas(app_, monkeypatch):
    monkeypatch.setenv('DB_BASES', 'MATRIZ=erp_matriz;NORTE=erp_norte')
    turno('ana', 'Onde está a venda da Situação X?', resposta='Em trânsito',
          consultas=[{'ferramenta': 'localizar_venda', 'entrada': {'base': 'NORTE'}, 'ok': True}])
    turno('ana', 'Total a receber', agente='financeiro', resposta='R$ 10')
    turno('ti', 'quanto custou a entrega', resposta='Situacao: fechado 100%')
    turno('comparacao', 'pergunta do script')
    turno('ana', 'mês passado', f'{mes_antes(mes_atual())}-05 10:00:00')
    c = admin(app_)

    def lista(q=''):
        r = c.get('/api/uso/perguntas' + q).get_json()
        return [t['pergunta'] for t in r['perguntas']], r['total']

    assert lista()[1] == 3                                                 # sem scripts e só o mês atual
    assert lista('?pessoa=*')[1] == 4
    assert lista('?pessoa=ana')[1] == 2
    assert lista('?agente=financeiro') == (['Total a receber'], 1)
    assert lista('?q=situacao')[1] == 2                                    # sem acento, na pergunta ou na resposta
    assert lista('?q=SITUAÇÃO trânsito') == (['Onde está a venda da Situação X?'], 1)
    assert lista('?q=100%')[1] == 1 and lista('?q=_')[1] == 0              # % e _ não são curinga
    assert lista('?base=norte') == (['Onde está a venda da Situação X?'], 1)
    assert lista('?base=NAO-EXISTE')[1] == 3                               # base desconhecida: sem filtro
    assert lista(f'?mes={mes_antes(mes_atual())}') == (['mês passado'], 1)
    p1 = c.get('/api/uso/perguntas?limite=2').get_json()
    assert p1['total'] == 3 and len(p1['perguntas']) == 2 and 'resposta' not in p1['perguntas'][0]
    turno('ana', 'chegou no meio')                                         # nova pergunta não repete linha na página 2
    p2 = c.get(f"/api/uso/perguntas?limite=2&antes_de={p1['perguntas'][-1]['id']}").get_json()
    vistos = [t['id'] for t in p1['perguntas'] + p2['perguntas']]
    assert len(p2['perguntas']) == 1 and len(set(vistos)) == 3 and p2['total'] == 4
    assert c.get('/api/uso/perguntas?limite=x').status_code == 400
    assert c.get('/api/uso/perguntas?mes=2026-99').status_code == 400
    assert entrar(app_, 'ana', 'senha-da-ana-123').get('/api/uso/perguntas').status_code == 403


# --- turno aberto pelo admin ---
def test_turno_completo_so_para_admin(app_):
    conversa = registro.criar_conversa('ana', 'vendas', 'Venda 123')
    t1 = turno('ana', 'Onde está a venda 123?', conversa=conversa)
    registro.registrar_ferramenta(t1, 'ana', 'localizar_venda', {'venda': 123}, None, 850)
    registro.registrar_ferramenta(t1, 'ana', 'vendas_atrasadas', {'venda': 123}, 'Tempo esgotado', 30000)
    t2 = turno('ana', 'E a previsão?', conversa=conversa)
    registro.marcar_errada(t2, 'ana', 'previsão errada')
    c = admin(app_)
    t = c.get(f'/api/uso/turno/{t1}').get_json()['turno']
    assert t['nome'] == 'Ana' and t['agente'] == 'vendas' and t['pergunta'] == 'Onde está a venda 123?'
    assert [x['ok'] for x in t['consultas']] == [True, False] and t['consultas'][1]['erro'] == 'Tempo esgotado'
    assert t['consultas'][0]['entrada'] == {'venda': 123} and t['consultas'][0]['ms'] == 850
    assert t['uso']['chamadas'] == 1 and t['uso']['saida'] == 50_000 and t['uso']['cache_lido'] == 0
    assert [x['id'] for x in t['conversa']] == [t1, t2] and t['conversa'][1]['errada'] is True
    assert t['avaliacao'] is None
    assert c.get(f'/api/uso/turno/{t2}').get_json()['turno']['avaliacao']['comentario'] == 'previsão errada'
    assert c.get('/api/uso/turno/99999').status_code == 404
    assert entrar(app_, 'ana', 'senha-da-ana-123').get(f'/api/uso/turno/{t1}').status_code == 403


# --- exportação ---
def _ler_csv(resp):
    texto = resp.get_data(as_text=True)
    assert texto.startswith('﻿')
    return list(csv.reader(io.StringIO(texto[1:]), delimiter=';'))


def test_exportar_csv(app_):
    turno('ana', '=HYPERLINK("http://x")', resposta='linha 1\nlinha 2;com ponto e vírgula')
    turno('ana', 'Total a receber', agente='financeiro')
    turno('comparacao', 'script')
    c = admin(app_)
    r = c.get('/api/uso/exportar/perguntas.csv?agente=vendas')
    assert r.status_code == 200 and r.mimetype == 'text/csv'
    assert f'perguntas-{mes_atual()}.csv' in r.headers['Content-Disposition']
    linhas = _ler_csv(r)
    assert linhas[0][:5] == ['Quando', 'Pessoa', 'Login', 'Agente', 'Pergunta']
    assert len(linhas) == 2                                               # filtro de agente vale na exportação
    assert linhas[1][4].startswith("'=")                                  # não vira fórmula no Excel
    assert linhas[1][5] == 'linha 1 linha 2;com ponto e vírgula'
    pessoas = _ler_csv(c.get('/api/uso/exportar/pessoas.csv'))
    assert {(l[1], l[2]) for l in pessoas[1:]} == {('ana', 'pessoa'), ('comparacao', 'script')}
    assert pessoas[1][4] in ('2,0000', '1,0000')                          # decimal com vírgula
    assert _ler_csv(c.get('/api/uso/exportar/consultas.csv'))[0][0] == 'Consulta'
    assert c.get('/api/uso/exportar/outra.csv').status_code == 404
    assert c.get('/api/uso/exportar/pessoas.csv?mes=2999-01').status_code == 400
    assert entrar(app_, 'ana', 'senha-da-ana-123').get('/api/uso/exportar/pessoas.csv').status_code == 403
    assert 'senha_hash' not in c.get('/api/uso/exportar/pessoas.csv').get_data(as_text=True)


# --- último acesso ---
def test_ultimo_acesso_pelo_login_e_pela_ultima_pergunta(app_):
    turno('ana', 'antiga', '2026-01-05 08:00:00')
    assert registro.ultimos_acessos() == {'ana': '2026-01-05 08:00:00'}
    c = admin(app_)
    usuarios = {u['login']: u for u in c.get('/api/usuarios').get_json()['usuarios']}
    assert usuarios['ana']['ultimo_acesso'] == '2026-01-05 08:00:00'      # quem entrou antes: pela última pergunta
    assert usuarios['ti']['ultimo_acesso'][:10] == datetime.now().strftime('%Y-%m-%d')  # login gravado agora
    entrar(app_, 'ana', 'senha-da-ana-123')
    assert registro.ultimos_acessos()['ana'][:10] == datetime.now().strftime('%Y-%m-%d')
