import pytest

import agente
import banco
import bases
import ferramentas_vendas
import ferramentas_financeiro
import registro

TRES = 'MATRIZ=erp_matriz;NORTE=erp_norte;SUL=erp_sul'


@pytest.fixture
def tres(monkeypatch):
    monkeypatch.setenv('DB_BASES', TRES)
    banco.limpar_cache()


def test_sem_db_bases_so_a_matriz_no_db_database(monkeypatch):
    monkeypatch.setenv('DB_DATABASE', 'db_unico')
    assert bases.configuradas() == {'MATRIZ': 'db_unico'}
    assert 'DATABASE=db_unico;' in banco._conn_str()


def test_configuracao(tres, monkeypatch):
    assert bases.configuradas() == {'MATRIZ': 'erp_matriz', 'NORTE': 'erp_norte', 'SUL': 'erp_sul'}
    assert bases.com_estoque() == {'MATRIZ'} and bases.exibir('NORTE') == 'Norte'
    for ruim in ('MATRIZ=db;MATRIZ=outro', 'MATRIZ=db x', 'matriz', '1A=db'):
        monkeypatch.setenv('DB_BASES', ruim)
        with pytest.raises(bases.ConfiguracaoInvalida):
            bases.configuradas()


def test_bases_da_pessoa(tres):
    assert bases.da_pessoa({'login': 'ana'}) == (['MATRIZ'], 'MATRIZ')
    assert bases.da_pessoa({'bases': ['NORTE'], 'base': 'NORTE'}) == (['MATRIZ', 'NORTE'], 'NORTE')
    assert bases.da_pessoa({'base': 'SUL'}) == (['MATRIZ'], 'MATRIZ')  # padrão não liberada: volta para a MATRIZ
    assert bases.da_pessoa({'admin': True}) == (['MATRIZ', 'NORTE', 'SUL'], 'MATRIZ')


def test_usando_troca_o_banco_e_a_copia_da_view(tres, monkeypatch):
    assert 'DATABASE=erp_matriz;' in banco._conn_str()
    with banco.usando('norte'):
        assert 'DATABASE=erp_norte;' in banco._conn_str()
    with banco.usando('OUTRA'), pytest.raises(banco.ErroBanco):
        banco._conn_str()
    lidas = []
    monkeypatch.setattr(banco, 'consultar', lambda nome, timeout=0: lidas.append(banco.base_atual()) or [{'b': banco.base_atual()}])
    with banco.usando('MATRIZ'):
        assert banco.vendas_em_andamento()[0] == [{'b': 'MATRIZ'}]
        banco.vendas_em_andamento()
    with banco.usando('NORTE'):
        assert banco.vendas_em_andamento()[0] == [{'b': 'NORTE'}]
    assert lidas == ['MATRIZ', 'NORTE']  # uma leitura por base; a segunda da MATRIZ veio da cópia


def test_ferramenta_na_base(tres, monkeypatch):
    vistas = []
    monkeypatch.setattr(ferramentas_vendas, 'executar',
                        lambda nome, entrada: vistas.append((banco.base_atual(), entrada)) or ({'ok': 1}, None))
    monkeypatch.setattr(ferramentas_financeiro, 'executar',
                        lambda nome, entrada: vistas.append((banco.base_atual(), entrada)) or ({'ok': 1}, None))
    vendas, fin = agente.AGENTES['vendas'], agente.AGENTES['financeiro']
    lib = ['MATRIZ', 'NORTE']
    r, erro, base = agente._executar_na_base(vendas, 'buscar_cliente', {'chave': '1'}, lib, 'NORTE')
    assert (r, erro, base) == ({'base': 'Norte', 'ok': 1}, None, 'NORTE')
    assert vistas[-1] == ('NORTE', {'chave': '1'})  # o campo base não chega na ferramenta
    assert agente._executar_na_base(vendas, 'buscar_cliente', {'chave': '1', 'base': 'matriz'}, lib, 'NORTE')[2] == 'MATRIZ'
    _, erro, _ = agente._executar_na_base(fin, 'cobrancas_em_aberto', {'base': 'SUL'}, lib, 'MATRIZ')
    assert 'não está liberada' in erro
    _, erro, _ = agente._executar_na_base(fin, 'cobrancas_em_aberto', {'base': 'XYZ'}, lib, 'MATRIZ')
    assert 'desconhecida' in erro
    _, erro, _ = agente._executar_na_base(vendas, 'estoque_do_produto', {'produto': 'X'}, lib, 'NORTE')
    assert 'estoque' in erro
    assert len(vistas) == 2  # as recusadas não rodaram


def test_definicoes_ganham_base_so_com_varias_bases(monkeypatch):
    assert all('base' not in d['input_schema'].get('properties', {}) for d in agente.AGENTES['vendas'].definicoes)
    monkeypatch.setenv('DB_BASES', TRES)
    defs = {d['name']: d for d in agente.AGENTES['financeiro'].definicoes}
    assert defs['vendas_do_periodo']['input_schema']['properties']['base']['enum'] == ['MATRIZ', 'NORTE', 'SUL']
    assert 'base' not in defs['registrar_sugestao']['input_schema']['properties']
    assert 'base' not in ferramentas_financeiro.DEFINICOES[0]['input_schema']['properties']  # original intacto


def test_responder_diz_as_bases_e_registra_a_base(tres, falso, monkeypatch):
    monkeypatch.setattr(ferramentas_financeiro, 'executar', lambda nome, entrada: ({'saldo': 1}, None))
    R, t, fe = falso['Resposta'], falso['texto'], falso['ferramenta']
    cliente = falso['ClienteFalso']([R([fe('cobrancas_em_aberto', {})], 'tool_use'), R([t('ok')], 'end_turn')])
    conversa = registro.criar_conversa('ana', 'financeiro', 'x')
    turno = registro.abrir_turno(conversa, 'ana', 'x')
    _, _, consultas, novas = agente.responder(agente.AGENTES['financeiro'], conversa, turno, 'ana', 'quanto?', [],
                                              cliente=cliente, bases_pessoa=(['MATRIZ', 'NORTE'], 'NORTE'))
    assert '[Base padrão desta pessoa: Norte; também liberadas: Matriz]' in novas[0]['content'][0]['text']
    assert consultas[0]['entrada'] == {'base': 'NORTE'}
    assert '"base": "Norte"' in novas[2]['content'][0]['content']
