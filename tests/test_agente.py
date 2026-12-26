import agente
import ferramentas_vendas
import registro


def _turno():
    conversa = registro.criar_conversa('ana', 'vendas', 'teste')
    return conversa, registro.abrir_turno(conversa, 'ana', 'onde está?')


def test_turno_com_ferramenta_registra_custo_consulta_e_historico(falso, monkeypatch):
    monkeypatch.setattr(ferramentas_vendas, 'executar', lambda nome, entrada: ({'encontradas': 1}, None))
    R, t, fe = falso['Resposta'], falso['texto'], falso['ferramenta']
    cliente = falso['ClienteFalso']([
        R([t('Vou consultar.'), fe('localizar_venda', {'numero': 10234})], 'tool_use'),
        R([t('A venda 10234 está em separação.')], 'end_turn'),
    ])
    conversa, turno = _turno()
    status, resposta, consultas, novas = agente.responder(agente.AGENTES['vendas'], conversa, turno, 'ana',
                                                         'onde está a venda 10234?', [], cliente=cliente)
    assert status == 'ok' and resposta == 'A venda 10234 está em separação.'
    assert consultas == [{'ferramenta': 'localizar_venda', 'entrada': {'numero': 10234}, 'ok': True}]
    assert [m['role'] for m in novas] == ['user', 'assistant', 'user', 'assistant']
    assert novas[0]['content'][0]['text'].startswith('[Agora: ')
    assert novas[2]['content'][0]['tool_use_id'] == 'tu_1'
    # o segundo pedido leva o primeiro inteiro (só acrescentado) e as instruções fixas em cache
    p1, p2 = cliente.pedidos
    assert p2['messages'][:len(p1['messages'])] == p1['messages']
    assert p1['system'][0]['cache_control'] == {'type': 'ephemeral'}
    assert p1['model'] == 'claude-opus-5-5' and p1['fallbacks'] == 'default'
    total = registro.fechar_turno(turno, conversa, status, resposta, consultas, novas)
    assert total > 0
    assert len(registro.historico(conversa)) == 4
    with registro.conexao() as conn:
        assert conn.execute('SELECT COUNT(*) FROM ferramentas').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM uso').fetchone()[0] == 2


def test_erro_da_ferramenta_volta_marcado(falso, monkeypatch):
    monkeypatch.setattr(ferramentas_vendas, 'executar', lambda nome, entrada: (None, 'produto inválido'))
    R, t, fe = falso['Resposta'], falso['texto'], falso['ferramenta']
    cliente = falso['ClienteFalso']([R([fe('estoque_do_produto', {'produto': 'x'})], 'tool_use'), R([t('Qual produto?')], 'end_turn')])
    conversa, turno = _turno()
    _, _, consultas, novas = agente.responder(agente.AGENTES['vendas'], conversa, turno, 'ana', 'p', [], cliente=cliente)
    assert novas[2]['content'][0]['is_error'] is True
    assert consultas[0]['ok'] is False


def test_limite_de_passos(falso, monkeypatch):
    monkeypatch.setattr(ferramentas_vendas, 'executar', lambda nome, entrada: ({}, None))
    R, fe = falso['Resposta'], falso['ferramenta']
    cliente = falso['ClienteFalso']([R([fe('vendas_por_situacao', {})], 'tool_use') for _ in range(agente.MAX_PASSOS)])
    conversa, turno = _turno()
    status, resposta, _, _ = agente.responder(agente.AGENTES['vendas'], conversa, turno, 'ana', 'p', [], cliente=cliente)
    assert status == 'incompleto' and 'específico' in resposta


def test_recusa(falso):
    cliente = falso['ClienteFalso']([falso['Resposta']([], 'refusal')])
    conversa, turno = _turno()
    status, resposta, _, _ = agente.responder(agente.AGENTES['vendas'], conversa, turno, 'ana', 'p', [], cliente=cliente)
    assert status == 'recusado'


def test_sem_chave_fica_indisponivel():
    import pytest
    with pytest.raises(agente.Indisponivel):
        agente._cliente()


def test_custo_por_modelo():
    assert abs(registro.custo('claude-opus-5-5', 1_000_000, 0, 0, 0) - 4.0) < 1e-9
    assert abs(registro.custo('claude-opus-5-5', 0, 1_000_000, 1_000_000, 1_000_000) - (5.0 + 0.2 + 20.0)) < 1e-9
    assert abs(registro.custo('claude-sonnet-5-5', 0, 0, 0, 1_000_000) - 10.0) < 1e-9


def test_recusa_nao_suja_o_historico(falso):
    cliente = falso['ClienteFalso']([falso['Resposta']([], 'refusal')])
    conversa, turno = _turno()
    _, _, _, novas = agente.responder(agente.AGENTES['vendas'], conversa, turno, 'ana', 'p', [], cliente=cliente)
    assert novas == []


def test_corte_por_tamanho_nao_deixa_tool_use_pendente(falso):
    R, t, fe = falso['Resposta'], falso['texto'], falso['ferramenta']
    cliente = falso['ClienteFalso']([R([t('Parcial'), fe('vendas_por_situacao', {})], 'max_tokens')])
    conversa, turno = _turno()
    status, _, _, novas = agente.responder(agente.AGENTES['vendas'], conversa, turno, 'ana', 'p', [], cliente=cliente)
    assert status == 'incompleto'
    assert all(b['type'] == 'text' for b in novas[-1]['content'])


def test_turno_orfao_fecha_ao_iniciar():
    conversa, turno = _turno()
    registro.iniciar()
    assert registro.turnos(conversa)[0]['status'] == 'erro'


def test_sugestao_fica_registrada_e_nao_consulta_o_erp(falso, monkeypatch):
    monkeypatch.setattr(ferramentas_vendas, 'executar', lambda *a: (_ for _ in ()).throw(AssertionError('não devia')))
    R, t, fe = falso['Resposta'], falso['texto'], falso['ferramenta']
    cliente = falso['ClienteFalso']([R([fe('registrar_sugestao', {'dado_que_falta': 'consumo de energia'})], 'tool_use'),
                                     R([t('Ainda não tenho esse dado.')], 'end_turn')])
    conversa, turno = _turno()
    _, _, consultas, _ = agente.responder(agente.AGENTES['vendas'], conversa, turno, 'ana', 'quanto energia?', [],
                                          cliente=cliente, modelo_usado='claude-sonnet-5-5')
    assert cliente.pedidos[0]['model'] == 'claude-sonnet-5-5'
    assert consultas[0]['ferramenta'] == 'registrar_sugestao'
    resumo = registro.resumo_mes()
    assert resumo['pedidos'][0]['perguntas'][0]['falta'] == 'consumo de energia'
    assert resumo['pedidos'][0]['titulo'] == 'consumo de energia' and resumo['pedidos'][0]['situacao'] == 'novo'
    assert resumo['consultas'] == []  # sugestão não conta como consulta ao ERP
