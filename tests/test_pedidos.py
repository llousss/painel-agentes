"""Fila "Consultas que faltaram": pedidos, triagem, juntar, texto para o Claude Code, testar de novo, liberar
agente e o aviso para quem perguntou."""
import json

import pytest
from werkzeug.security import generate_password_hash

import registro
from test_app import entrar, esperar


def _sugestao(login, pergunta, falta='consulta de caixas', agente='vendas', resposta='Ainda não tenho esse dado.'):
    conversa = registro.criar_conversa(login, agente, pergunta)
    turno = registro.abrir_turno(conversa, login, pergunta)
    registro.fechar_turno(turno, conversa, 'ok', resposta,
                          [{'ferramenta': 'registrar_sugestao', 'entrada': {}, 'ok': True}], [])
    registro.registrar_sugestao(turno, login, agente, pergunta, falta)
    return turno


def test_mesma_pergunta_cai_no_mesmo_pedido_aberto():
    _sugestao('ana', 'Quanto energia gastamos ontem?', 'consumo de energia')
    _sugestao('bia', '  quanto ENERGIA gastamos ontem ', 'energia por dia')
    _sugestao('ana', 'Qual o saldo do banco?', 'saldo')
    lista = registro.pedidos()
    assert len(lista) == 2
    energia = next(p for p in lista if p['titulo'] == 'consumo de energia')
    assert [s['login'] for s in energia['perguntas']] == ['ana', 'bia']
    assert energia['perguntas'][0]['resposta'] == 'Ainda não tenho esse dado.'
    # depois de resolvido, a mesma pergunta abre outro pedido (a resposta não veio)
    registro.alterar_pedido(energia['id'], situacao='resolvido')
    _sugestao('caio', 'Quanto energia gastamos ontem?', 'consumo de energia')
    assert len(registro.pedidos()) == 3


def test_sugestoes_antigas_viram_pedidos_sem_aviso():
    turno = registro.abrir_turno(registro.criar_conversa('ana', 'vendas', 'x'), 'ana', 'x')
    with registro.conexao() as conn:
        for pergunta, conferida in (('tempo nos clientes?', '2026-12-11 10:00:00'), ('Tempo nos clientes', '2026-12-11 10:00:01'),
                                    ('Comissão do vendedor?', None), ('comissão do vendedor', None)):
            conn.execute('INSERT INTO sugestoes (turno_id, login, agente, pergunta, falta, criado_em, conferida_em) '
                         'VALUES (?, ?, ?, ?, ?, ?, ?)', (turno, 'ana', 'vendas', pergunta, 'f ' + pergunta, '2026-12-10 09:00:00', conferida))
    registro.iniciar()
    registro.iniciar()  # de novo não muda nada
    lista = registro.pedidos()
    assert sorted((p['situacao'], len(p['perguntas'])) for p in lista) == [('novo', 2), ('resolvido', 2)]
    resolvido = next(p for p in lista if p['situacao'] == 'resolvido')
    assert resolvido['encerrado_em'] and all(s['aviso_visto_em'] for s in resolvido['perguntas'])
    assert registro.avisos('ana') == []


def test_aviso_quando_resolve_e_some_depois_de_visto():
    _sugestao('ana', 'Quanto energia?', 'energia')
    t2 = _sugestao('ana', 'quanto energia', 'energia')
    p = registro.pedidos()[0]
    assert registro.avisos('ana') == []
    registro.alterar_pedido(p['id'], situacao='andamento')
    assert registro.avisos('ana') == [] and registro.pedido(p['id'])['encerrado_em'] is None
    registro.alterar_pedido(p['id'], situacao='resolvido', agente_resposta='financeiro')
    avisos = registro.avisos('ana')
    assert len(avisos) == 1 and avisos[0]['agente'] == 'financeiro'        # a mesma pergunta duas vezes: um aviso
    assert registro.avisos('bia') == []
    assert not registro.aviso_visto(avisos[0]['id'], 'bia')                # aviso de outra pessoa
    assert registro.aviso_visto(avisos[0]['id'], 'ana')
    assert registro.avisos('ana') == []
    # reaberto e resolvido de novo: avisa de novo
    registro.alterar_pedido(p['id'], situacao='andamento')
    registro.alterar_pedido(p['id'], situacao='resolvido')
    assert len(registro.avisos('ana')) == 1
    # descartado não avisa
    registro.alterar_pedido(p['id'], situacao='descartado')
    assert registro.avisos('ana') == []
    assert t2


def test_juntar_pedidos():
    _sugestao('ana', 'Comissão por período?', 'Comissão por período')
    _sugestao('bia', 'visitas do vendedor de 16 a 30/11', 'visitas por vendedor')
    a, b = sorted(p['id'] for p in registro.pedidos())
    assert not registro.juntar_pedidos(a, a) and not registro.juntar_pedidos(a, 999)
    assert registro.juntar_pedidos(b, a)
    lista = registro.pedidos()
    assert len(lista) == 1 and len(lista[0]['perguntas']) == 2


def test_teste_do_admin_nao_abre_pedido_novo():
    _sugestao('ana', 'Quanto energia?', 'energia')
    p = registro.pedidos()[0]
    turno = registro.abrir_turno(registro.criar_conversa('ti', 'vendas', 'teste'), 'ti', 'Quanto energia?')
    registro.marcar_teste(p['id'], turno)
    registro.registrar_sugestao(turno, 'ti', 'vendas', 'Quanto energia?', 'energia')
    assert len(registro.pedidos()) == 1 and len(registro.pedidos()[0]['perguntas']) == 1


# --- API ---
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


def _admin(app_):
    c = app_.app.test_client()
    _, csrf = entrar(c, 'ti', 'senha-do-ti-1234')
    return c, {'X-CSRF-Token': csrf}


def test_so_admin_mexe_na_fila(app_):
    _sugestao('ana', 'Quanto energia?', 'energia')
    pid = registro.pedidos()[0]['id']
    c = app_.app.test_client()
    _, csrf = entrar(c, 'ana', 'senha-da-ana-123')
    h = {'X-CSRF-Token': csrf}
    assert c.post(f'/api/pedidos/{pid}', json={'situacao': 'resolvido'}, headers=h).status_code == 403
    assert c.get(f'/api/pedidos/{pid}/texto').status_code == 403
    assert c.post(f'/api/pedidos/{pid}/testar', json={}, headers=h).status_code == 403
    assert c.post(f'/api/pedidos/{pid}/liberar', json={'login': 'ana', 'agente': 'financeiro'}, headers=h).status_code == 403
    assert c.post(f'/api/pedidos/{pid}/juntar', json={'destino': pid}, headers=h).status_code == 403
    assert registro.pedido(pid)['situacao'] == 'novo'


def test_triagem_pela_api(app_):
    _sugestao('ana', 'Quanto energia?', 'energia')
    _sugestao('ana', 'Consumo por unidade', 'consumo por unidade')
    a, b = sorted(p['id'] for p in registro.pedidos())
    c, h = _admin(app_)
    d = c.get('/api/uso').get_json()
    assert len(d['pedidos']) == 2
    s = d['pedidos'][0]['perguntas'][0]
    assert s['nome'] == 'Ana' and s['acesso'] == {'vendas': True, 'financeiro': False} and s['no_cadastro']
    assert c.post(f'/api/pedidos/{a}', json={'situacao': 'xyz'}, headers=h).status_code == 400
    assert c.post(f'/api/pedidos/{a}', json={'tipo': 'xyz'}, headers=h).status_code == 400
    assert c.post(f'/api/pedidos/{a}', json={'agente_resposta': 'nao-existe'}, headers=h).status_code == 400
    assert c.post(f'/api/pedidos/{a}', json={}, headers=h).status_code == 400
    assert c.post('/api/pedidos/999', json={'situacao': 'andamento'}, headers=h).status_code == 404
    r = c.post(f'/api/pedidos/{a}', json={'situacao': 'descartado', 'tipo': 'sem_dado', 'nota': '  não  existe no ERP '},
               headers=h).get_json()['pedido']
    assert (r['situacao'], r['tipo'], r['nota']) == ('descartado', 'sem_dado', 'não existe no ERP') and r['encerrado_em']
    assert c.post(f'/api/pedidos/{b}/juntar', json={'destino': b}, headers=h).status_code == 400
    assert c.post(f'/api/pedidos/{b}/juntar', json={'destino': 999}, headers=h).status_code == 404
    assert c.post(f'/api/pedidos/{b}/juntar', json={'destino': a}, headers=h).status_code == 404   # a está descartado
    r = c.post(f'/api/pedidos/{a}/juntar', json={'destino': b}, headers=h).get_json()['pedido']
    assert r['id'] == b and len(r['perguntas']) == 2 and registro.pedido(a) is None


def test_texto_para_o_claude_code(app_):
    _sugestao('ana', 'Quanto energia?', 'consumo de energia por dia', resposta='Não tenho esse dado.\nRegistrei para o TI.')
    pid = registro.pedidos()[0]['id']
    c, h = _admin(app_)
    texto = c.get(f'/api/pedidos/{pid}/texto').get_json()['texto']
    assert f'pedido nº {pid}' in texto and '"Quanto energia?" (Ana,' in texto
    assert 'consumo de energia por dia' in texto and '   > Registrei para o TI.' in texto
    assert 'localizar_venda' in texto and 'registrar_sugestao' not in texto
    assert 'SQL só SELECT' in texto and 'tests/' in texto


def test_testar_de_novo_roda_como_admin_na_base_de_quem_pediu(app_, monkeypatch):
    _sugestao('ana', 'Quanto energia?', 'energia')
    pid = registro.pedidos()[0]['id']
    visto = {}

    def responder(agente_, conversa, turno, login, pergunta, historico, progresso=None, cliente=None, bases_pessoa=None, **k):
        visto.update(agente=agente_.nome, login=login, pergunta=pergunta, bases=bases_pessoa)
        registro.registrar_sugestao(turno, login, agente_.nome, pergunta, 'energia')  # ainda falta: não abre outro pedido
        return 'ok', 'Ainda não tenho.', [{'ferramenta': 'registrar_sugestao', 'entrada': {}, 'ok': True}], []
    monkeypatch.setattr(app_.agente, 'responder', responder)
    c, h = _admin(app_)
    r = c.post(f'/api/pedidos/{pid}/testar', json={}, headers=h)
    assert r.status_code == 202
    fim = esperar(c, r.get_json()['turno_id'], h['X-CSRF-Token'])
    assert fim['resposta'] == 'Ainda não tenho.'
    assert visto['agente'] == 'vendas' and visto['login'] == 'ti' and visto['pergunta'] == 'Quanto energia?'
    assert visto['bases'][1] == 'MATRIZ'
    p = registro.pedido(pid)
    assert p['teste']['resposta'] == 'Ainda não tenho.' and len(p['perguntas']) == 1
    assert len(registro.pedidos()) == 1
    conversas = c.get('/api/conversas?agente=vendas').get_json()['conversas']
    assert conversas[0]['titulo'].startswith(f'Teste do pedido {pid}')


def test_liberar_agente_resolve_e_avisa(app_):
    _sugestao('ana', 'Quanto pago ao vendedor dia 15/12?', 'Comissão por período')
    pid = registro.pedidos()[0]['id']
    c, h = _admin(app_)
    assert c.post(f'/api/pedidos/{pid}/liberar', json={'login': 'ti', 'agente': 'financeiro'}, headers=h).status_code == 400
    assert c.post(f'/api/pedidos/{pid}/liberar', json={'login': 'ana', 'agente': 'xyz'}, headers=h).status_code == 400
    p = c.post(f'/api/pedidos/{pid}/liberar', json={'login': 'ana', 'agente': 'financeiro'}, headers=h).get_json()['pedido']
    assert p['situacao'] == 'resolvido' and p['tipo'] == 'acesso' and p['agente_resposta'] == 'financeiro'
    assert p['perguntas'][0]['acesso']['financeiro'] is True

    ana = app_.app.test_client()
    _, csrf = entrar(ana, 'ana', 'senha-da-ana-123')
    avisos = ana.get('/api/avisos').get_json()['avisos']
    assert len(avisos) == 1 and avisos[0]['agente'] == 'financeiro' and avisos[0]['titulo_agente'] == 'Financeiro'
    assert c.post(f"/api/avisos/{avisos[0]['id']}/visto", json={}, headers=h).status_code == 404   # não é do admin
    assert ana.post(f"/api/avisos/{avisos[0]['id']}/visto", json={}, headers={'X-CSRF-Token': csrf}).status_code == 200
    assert ana.get('/api/avisos').get_json()['avisos'] == []


def test_aviso_so_de_agente_que_a_pessoa_usa(app_):
    _sugestao('ana', 'Saldo do banco?', 'saldo')
    pid = registro.pedidos()[0]['id']
    registro.alterar_pedido(pid, situacao='resolvido', agente_resposta='financeiro')
    ana = app_.app.test_client()
    entrar(ana, 'ana', 'senha-da-ana-123')
    assert ana.get('/api/avisos').get_json()['avisos'] == []   # Ana não usa o Financeiro: o aviso não leva a nada


def test_agente_registra_pedido_de_acesso_a_outro_agente(falso):
    import agente
    R, t, fe = falso['Resposta'], falso['texto'], falso['ferramenta']
    cliente = falso['ClienteFalso']([
        R([fe('registrar_sugestao', {'dado_que_falta': 'comissão do vendedor por período', 'agente_que_responde': 'financeiro'})], 'tool_use'),
        R([t('Quem responde é o Financeiro; pedi o acesso ao TI.')], 'end_turn')])
    conversa = registro.criar_conversa('ana', 'vendas', 'x')
    turno = registro.abrir_turno(conversa, 'ana', 'quanto pago ao vendedor dia 15/12?')
    agente.responder(agente.AGENTES['vendas'], conversa, turno, 'ana', 'quanto pago ao vendedor dia 15/12?', [],
                     cliente=cliente, agentes_pessoa=['Vendas e Estoque'])
    assert 'Agentes que esta pessoa usa: Vendas e Estoque' in cliente.pedidos[0]['messages'][0]['content'][0]['text']
    p = registro.pedidos()[0]
    assert (p['tipo'], p['agente_resposta'], p['agente']) == ('acesso', 'financeiro', 'vendas')


def test_agente_que_responde_invalido_e_ignorado():
    import agente
    turno = registro.abrir_turno(registro.criar_conversa('ana', 'vendas', 'x'), 'ana', 'x')
    agente._sugestao(turno, 'ana', 'vendas', 'x', {'dado_que_falta': 'y', 'agente_que_responde': 'vendas'})
    p = registro.pedidos()[0]
    assert p['tipo'] == '' and p['agente_resposta'] is None


def test_nao_junta_em_pedido_encerrado():
    _sugestao('ana', 'Quanto energia?', 'energia')
    _sugestao('bia', 'Consumo de energia por dia', 'energia por dia')
    a, b = sorted(p['id'] for p in registro.pedidos())
    registro.alterar_pedido(a, situacao='resolvido')
    assert not registro.juntar_pedidos(b, a)
    assert registro.avisos('bia') == []


def test_agente_que_responde_em_qualquer_tipo(app_):
    _sugestao('ana', 'Comissão por período?', 'Comissão por período')
    pid = registro.pedidos()[0]['id']
    c, h = _admin(app_)
    r = c.post(f'/api/pedidos/{pid}', json={'tipo': 'ajuste', 'agente_resposta': 'financeiro'}, headers=h).get_json()['pedido']
    assert (r['tipo'], r['agente_resposta']) == ('ajuste', 'financeiro')
    registro.alterar_pedido(pid, situacao='resolvido')
    assert registro.avisos('ana')[0]['agente'] == 'financeiro'
    r = c.post(f'/api/pedidos/{pid}', json={'agente_resposta': ''}, headers=h).get_json()['pedido']
    assert r['agente_resposta'] is None and registro.avisos('ana')[0]['agente'] == 'vendas'
