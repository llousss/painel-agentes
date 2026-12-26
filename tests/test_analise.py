"""Aba Análise: agrupamento de perguntas repetidas, virar pedido, % de cache, eficiência, percentis com poucos dados,
mapa de calor, saúde das consultas e a migração de duracao_ms."""
import sqlite3

import analise
import registro
from test_admin_uso import admin, app_, entrar, mes_atual, turno  # noqa: F401 (fixture app_)


def _periodo(mes=None):
    return registro.periodo_mes(mes)[1:]


# --- agrupamento ---
def test_chave_ignora_codigo_data_numero_cnpj_e_palavras_vazias():
    a = analise.chave_pergunta('Quais as vendas do produto PAP-0101 de hoje, 10/12?')
    b = analise.chave_pergunta('quais vendas do produto CAN-9876 em 05/11/2026')
    c = analise.chave_pergunta('Me mostra as vendas do produto TEC1234 em 2026-12-01')
    assert a == b == c == 'produto venda'
    assert analise.chave_pergunta('Faturamento do cliente 12.345.678/0001-90 em dezembro') == \
        analise.chave_pergunta('faturamento do cliente 98765432000110 em novembro') == 'cliente faturamento'
    assert analise.chave_pergunta('Situação da nota 4567') == analise.chave_pergunta('situacao das notas 99') == 'nota situacao'
    assert analise.chave_pergunta('123 de 10/12?') is None


def test_semelhanca_junta_chaves_parecidas_e_separa_assuntos_diferentes():
    destino = analise.agrupar_chaves({'cliente produto venda': 5, 'cliente produto venda status': 2, 'boleto pago': 3,
                                      'venda': 1})
    assert destino['cliente produto venda status'] == 'cliente produto venda'   # 3/4 = 0,75
    assert destino['boleto pago'] == 'boleto pago'
    assert destino['venda'] == 'venda'                                     # 1/3: assunto mais amplo, fica à parte


def test_repetidas_agrupa_codigos_e_datas_diferentes():
    turno('ana', 'Vendas do produto PAP-0101 hoje?', agente='vendas')
    turno('bia', 'vendas do produto CAN-9876 em 10/12', agente='vendas')
    turno('ana', 'Quais vendas do produto TEC-1234 de ontem', agente='vendas')
    turno('ana', 'Total a receber', agente='financeiro')
    turno('comparacao', 'vendas do produto PAP-1111', agente='vendas')        # script: fora
    grupos = analise.repetidas(*_periodo(), excluir=('comparacao',))
    assert len(grupos) == 1
    g = grupos[0]
    assert (g['grupo'], g['vezes'], g['pessoas'], g['agentes']) == ('produto venda', 3, 2, ['vendas'])
    assert round(g['custo'], 2) == 3.0
    assert [e['pergunta'] for e in g['exemplos']][0] == 'Quais vendas do produto TEC-1234 de ontem'
    assert g['pedido_id'] is None and g['membros'] == ['produto venda']
    # com o script entra também
    assert analise.repetidas(*_periodo())[0]['vezes'] == 4


def test_virar_pedido_cria_atalho_sem_aviso_e_nao_duplica(app_):
    for p in ('Vendas do produto PAP-0101 hoje?', 'vendas do produto CAN-9876 em 10/12'):
        turno('ana', p)
    c = admin(app_)
    with c.session_transaction() as s:
        csrf = s['csrf']
    r = c.post('/api/uso/analise/pedido', json={'membros': ['produto venda']}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 201
    p = r.get_json()['pedido']
    assert (p['tipo'], p['situacao'], p['agente'], len(p['perguntas'])) == ('atalho', 'novo', 'vendas', 2)
    # de novo: devolve o mesmo pedido
    r2 = c.post('/api/uso/analise/pedido', json={'membros': ['produto venda']}, headers={'X-CSRF-Token': csrf})
    assert r2.status_code == 200 and r2.get_json()['pedido']['id'] == p['id'] and r2.get_json()['novo'] is False
    assert analise.repetidas(*_periodo())[0]['pedido_id'] == p['id']
    # resolvido: atalho não manda "agora tem resposta" para quem perguntou
    registro.alterar_pedido(p['id'], situacao='resolvido')
    assert registro.avisos('ana') == []
    # reaberto e resolvido de novo: continua sem aviso
    registro.alterar_pedido(p['id'], situacao='andamento')
    registro.alterar_pedido(p['id'], situacao='resolvido')
    assert registro.avisos('ana') == []
    # trocar o tipo de um pedido de consulta que faltou para atalho não tira o aviso de quem perguntou
    t = turno('bia', 'Quanto de caixa gastamos?')
    registro.registrar_sugestao(t, 'bia', 'vendas', 'Quanto de caixa gastamos?', 'consulta de caixas')
    outro = registro.pedidos()[0]['id']
    registro.alterar_pedido(outro, tipo='atalho', situacao='resolvido')
    assert [a['pergunta'] for a in registro.avisos('bia')] == ['Quanto de caixa gastamos?']
    # pergunta já num pedido aberto da fila: devolve esse, não cria outro
    for q in ('Quanto de caixa gastamos?', 'quanto de caixas gastamos'):
        turno('bia', q)
    t2 = turno('bia', 'Quanto de caixa gastamos?')
    registro.registrar_sugestao(t2, 'bia', 'vendas', 'Quanto de caixa gastamos?', 'consulta de caixas')
    aberto = registro.pedidos()[0]['id']
    r3 = c.post('/api/uso/analise/pedido', json={'membros': ['caixa gastamo']}, headers={'X-CSRF-Token': csrf})
    assert r3.status_code == 200 and r3.get_json()['pedido']['id'] == aberto
    # grupo que não existe / inválido
    assert c.post('/api/uso/analise/pedido', json={'membros': ['nada disso']}, headers={'X-CSRF-Token': csrf}).status_code == 404
    assert c.post('/api/uso/analise/pedido', json={'membros': [5]}, headers={'X-CSRF-Token': csrf}).status_code == 400


def test_rotas_da_analise_so_para_admin(app_):
    c = entrar(app_, 'ana', 'senha-da-ana-123')
    with c.session_transaction() as s:
        csrf = s['csrf']
    assert c.get('/api/uso/analise').status_code == 403
    assert c.get('/api/uso/consultas/vendas_por_cliente/erros').status_code == 403
    assert c.post('/api/uso/analise/pedido', json={'membros': ['x']}, headers={'X-CSRF-Token': csrf}).status_code == 403
    assert admin(app_).get('/api/uso/analise?mes=2026-13').status_code == 400


# --- eficiência ---
def test_percentual_de_cache_e_metricas_por_agente_e_modelo(app_):
    conversa = registro.criar_conversa('ana', 'vendas', 'x')
    t1 = registro.abrir_turno(conversa, 'ana', 'p1')
    registro.registrar_uso(t1, 'ana', 'vendas', 'claude-opus-5-5', 100, 300, 600, 1000)    # cache 600/1000
    registro.fechar_turno(t1, conversa, 'ok', 'r', [], [])
    t2 = registro.abrir_turno(conversa, 'ana', 'p2')
    registro.registrar_uso(t2, 'ana', 'vendas', 'claude-haiku-5-5', 1000, 0, 0, 3000)      # sem cache
    registro.fechar_turno(t2, conversa, 'erro', 'r', [], [])
    registro.marcar_errada(t1, 'ana', 'veio errado')
    linha = analise.eficiencia(*_periodo())[0]
    assert linha['grupo'] == 'vendas' and linha['respostas'] == 2
    assert linha['cache'] == round(600 / 2000, 4)          # 600 lidos / (1100 + 300 + 600)
    assert linha['saida_media'] == 2000
    assert linha['taxa_errada'] == 0.5 and linha['taxa_erro'] == 0.5
    assert linha['com_duracao'] == 2 and linha['tempo_p50'] is not None
    custos = sorted([registro.custo('claude-opus-5-5', 100, 300, 600, 1000), registro.custo('claude-haiku-5-5', 1000, 0, 0, 3000)])
    assert abs(linha['custo_mediano'] - round(sum(custos) / 2, 5)) < 1e-5
    por_modelo = {m['grupo']: m for m in analise.eficiencia(*_periodo(), por='modelo')}
    assert por_modelo['claude-opus-5-5']['cache'] == 0.6
    assert por_modelo['claude-haiku-5-5']['cache'] == 0.0 and por_modelo['claude-haiku-5-5']['taxa_erro'] == 1.0


def test_p95_com_poucos_dados():
    with registro.conexao() as conn:
        conn.execute('CREATE TEMP TABLE v (grupo TEXT, valor REAL)')
        conn.executemany('INSERT INTO v VALUES (?, ?)', [('um', 7), ('dois', 1), ('dois', 9), ('tres', 3), ('tres', 1),
                                                         ('tres', 2), ('nulo', None)]
                         + [('vinte_e_um', i) for i in range(1, 22)])
        r = analise.percentis(conn, 'SELECT grupo, valor FROM v', ())
    assert r['um'] == {'n': 1, 'p50': 7, 'p95': 7}
    assert r['dois'] == {'n': 2, 'p50': 5, 'p95': 9}
    assert r['tres'] == {'n': 3, 'p50': 2, 'p95': 3}
    assert r['vinte_e_um']['p95'] == 20 and r['vinte_e_um']['p50'] == 11
    assert 'nulo' not in r


# --- duração do turno ---
def test_migracao_de_duracao_roda_duas_vezes_e_preenche(ambiente, monkeypatch):
    banco = ambiente / 'antigo.db'
    conn = sqlite3.connect(banco)
    conn.executescript(registro._ESQUEMA.replace('CREATE INDEX IF NOT EXISTS ix_turnos_data ON turnos (criado_em);', ''))
    conn.execute("INSERT INTO conversas (login, agente, titulo, criada_em, atualizada_em) VALUES ('ana', 'vendas', 't', '2026-12-01 10:00:00', '2026-12-01 10:00:00')")
    conn.execute("INSERT INTO turnos (conversa_id, login, pergunta, status, criado_em) VALUES (1, 'ana', 'antiga', 'ok', '2026-12-01 10:00:00')")
    conn.commit()
    conn.close()
    monkeypatch.setenv('PAINEL_AGENTES_DB', str(banco))
    registro.iniciar()
    registro.iniciar()  # de novo: não quebra nem duplica a coluna
    with registro.conexao() as c:
        colunas = [l['name'] for l in c.execute('PRAGMA table_info(turnos)')]
        assert colunas.count('duracao_ms') == 1
        assert c.execute('SELECT duracao_ms FROM turnos WHERE id = 1').fetchone()[0] is None
    t = registro.abrir_turno(1, 'ana', 'nova')
    registro.fechar_turno(t, 1, 'ok', 'r', [], [])
    with registro.conexao() as c:
        assert c.execute('SELECT duracao_ms FROM turnos WHERE id = ?', (t,)).fetchone()[0] >= 0
    info = analise.duracao_info('2026-12-01 00:00:00', '2027-01-01 00:00:00')
    assert info['sem_duracao'] >= 1 and info['com_duracao'] >= 1


def test_duracao_de_turno_aberto_por_outro_processo_vem_da_hora_gravada():
    conversa = registro.criar_conversa('ana', 'vendas', 'x')
    t = registro.abrir_turno(conversa, 'ana', 'p')
    registro._inicio_turno.pop(t)
    with registro.conexao() as conn:
        conn.execute("UPDATE turnos SET criado_em = datetime('now', 'localtime', '-3 seconds') WHERE id = ?", (t,))
    registro.fechar_turno(t, conversa, 'ok', 'r', [], [])
    with registro.conexao() as conn:
        assert 2000 <= conn.execute('SELECT duracao_ms FROM turnos WHERE id = ?', (t,)).fetchone()[0] <= 10000


# --- mapa de calor e consultas ---
def test_mapa_calor_por_dia_da_semana_e_hora():
    turno('ana', 'a', quando='2026-12-07 10:15:00')   # segunda
    turno('bia', 'b', quando='2026-12-07 10:40:00')
    turno('ana', 'c', quando='2026-12-13 22:05:00')   # domingo
    mapa = {(c['dia_semana'], c['hora']): c for c in analise.mapa_calor(*_periodo('2026-12'))}
    assert mapa[(1, 10)]['perguntas'] == 2 and round(mapa[(1, 10)]['custo'], 2) == 2.0
    assert mapa[(0, 22)]['perguntas'] == 1
    assert len(mapa) == 2


def test_saude_das_consultas_serie_p95_e_semana_lenta(app_):
    t = turno('ana', 'x')
    with registro.conexao() as conn:
        dias_antes = [(f"datetime('now', 'localtime', '-{d} days')", 1000) for d in (20, 19, 18, 17)]
        recentes = [("datetime('now', 'localtime', '-1 days')", 5000)] * 3
        for quando, ms in dias_antes + recentes:
            conn.execute(f"INSERT INTO ferramentas (turno_id, login, ferramenta, entrada, ok, erro, ms, criado_em) "
                         f"VALUES (?, 'ana', 'vendas_por_cliente', '{{\"cliente\": \"Aurora\"}}', 1, NULL, ?, {quando})", (t, ms))
        conn.execute("INSERT INTO ferramentas (turno_id, login, ferramenta, entrada, ok, erro, ms, criado_em) "
                     "VALUES (?, 'ana', 'vendas_por_cliente', '{}', 0, 'Timeout no ERP', 9000, datetime('now', 'localtime'))", (t,))
    inicio, fim = registro.periodo_mes(None)[1:]
    saude, _ = analise.saude_consultas('2000-01-01 00:00:00', fim)
    s = saude['vendas_por_cliente']
    assert s['p95'] == 9000 and s['vezes_semana'] == 4
    assert s['lenta_semana'] is True and s['fator_semana'] > 1.5
    assert sum(x['vezes'] for x in s['serie']) == 8 and sum(x['erros'] for x in s['serie']) == 1
    r = admin(app_).get('/api/uso/consultas/vendas_por_cliente/erros').get_json()
    assert r['falhas'] == 1 and r['erros'][0]['erro'] == 'Timeout no ERP' and r['erros'][0]['nome'] == 'Ana'
    assert r['lentas'][0]['ms'] == 9000
    uso = admin(app_).get('/api/uso').get_json()
    assert 'serie' in uso['consultas'][0] and 'p95' in uso['consultas'][0]


def test_api_analise_junta_tudo(app_):
    turno('ana', 'Vendas do produto PAP-0101 hoje?')
    turno('ana', 'vendas do produto CAN-9876')
    r = admin(app_).get(f'/api/uso/analise?mes={mes_atual()}').get_json()
    assert r['mes'] == mes_atual() and r['scripts'] is False
    assert r['repetidas'][0]['exemplos'][0]['nome'] == 'Ana'
    assert r['eficiencia']['agente'][0]['respostas'] == 2
    assert sum(c['perguntas'] for c in r['mapa_calor']) == 2
