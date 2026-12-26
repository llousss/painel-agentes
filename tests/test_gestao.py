"""Gestão e controle: histórico de ações dos admins, limite por pessoa, configurações com precedência
tela > ambiente > padrão, encerrar sessões, ações em lote, auditoria "quem consultou" e aviso para todos."""
import json
from datetime import datetime, timedelta

import pytest
from werkzeug.security import generate_password_hash

import config_admin
import registro
from test_admin_uso import turno

SENHA_TI = 'senha-do-ti-1234'


@pytest.fixture
def app_(ambiente):
    (ambiente / 'usuarios.json').write_text(json.dumps({'usuarios': [
        {'login': 'ana', 'nome': 'Ana', 'ativo': True, 'admin': False, 'senha_hash': generate_password_hash('senha-da-ana-123')},
        {'login': 'bia', 'nome': 'Bia', 'ativo': True, 'admin': False, 'senha_hash': generate_password_hash('senha-da-bia-123')},
        {'login': 'ti', 'nome': 'TI', 'ativo': True, 'admin': True, 'senha_hash': generate_password_hash(SENHA_TI)},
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
    with c.session_transaction() as s:
        c.h = {'X-CSRF-Token': s['csrf']}
    return c


def ti(app_):
    return entrar(app_, 'ti', SENHA_TI)


def acoes(**filtros):
    return registro.acoes(**filtros)[0]


# --- histórico ---
def test_historico_grava_cada_acao_de_admin_sem_senha(app_):
    c = ti(app_)
    r = c.post('/api/usuarios', json={'login': 'caio', 'nome': 'Caio', 'senha': 'provisoria-123', 'limite': '7,5',
                                      'copiar_de': 'ana'}, headers=c.h)
    assert r.status_code == 201
    c.post('/api/usuarios/caio', json={'nome': 'Caio S.', 'limite': ''}, headers=c.h)
    c.post('/api/usuarios/caio', json={'ativo': False}, headers=c.h)
    c.post('/api/usuarios/caio', json={'admin': True, 'senha_admin': SENHA_TI}, headers=c.h)
    c.post('/api/usuarios/caio/senha', json={'senha': 'outra-provisoria-1', 'senha_admin': SENHA_TI}, headers=c.h)
    c.post('/api/usuarios/caio', json={'admin': False}, headers=c.h)
    c.post('/api/usuarios/bia/encerrar-sessoes', json={}, headers=c.h)
    c.post('/api/usuarios/caio/remover', json={}, headers=c.h)
    feitas = [a['acao'] for a in reversed(acoes(limite=100))]
    assert feitas == ['usuario_criar', 'usuario_alterar', 'usuario_desativar', 'admin_dar', 'usuario_senha_provisoria',
                      'admin_tirar', 'sessoes_encerrar', 'usuario_remover']
    criar = acoes(acao='usuario_criar')[0]
    assert criar['login'] == 'ti' and criar['alvo'] == 'caio'
    assert criar['detalhes']['copiou_acessos_de'] == 'ana' and criar['detalhes']['limite_mensal_usd'] == 7.5
    alterar = acoes(acao='usuario_alterar')[0]['detalhes']
    assert alterar == {'nome': {'de': 'Caio', 'para': 'Caio S.'}, 'limite_mensal_usd': {'de': 7.5, 'para': None}}
    with registro.conexao() as conn:
        tudo = ' '.join(l[0] for l in conn.execute('SELECT detalhes FROM acoes_admin'))
    assert 'provisoria' not in tudo and SENHA_TI not in tudo and 'hash' not in tudo


def test_historico_tira_chaves_de_segredo():
    registro.registrar_acao('ti', 'teste', 'x', {'senha': 'a', 'senha_hash': 'b', 'token': 'c', 'csrf': 'd',
                                                  'api_key': 'e', 'nome': 'ok', 'sub': {'password': 'f', 'base': 'MATRIZ'}})
    d = acoes()[0]['detalhes']
    assert d == {'nome': 'ok', 'sub': {'base': 'MATRIZ'}}


def test_historico_pedido_conferir_exportar_e_filtros(app_):
    c = ti(app_)
    t = turno('ana', 'quantas vendas?')
    registro.marcar_errada(t, 'ana', 'errado')
    assert c.post(f'/api/uso/errada/{t}/conferida', json={'conferida': True}, headers=c.h).status_code == 200
    assert c.get('/api/uso/exportar/pessoas.csv').status_code == 200
    r = c.get('/api/admin/acoes?acao=resposta_conferir').get_json()
    assert r['total'] == 1 and r['acoes'][0]['alvo'] == f'turno {t}'
    assert set(r['tipos']) == {'resposta_conferir', 'exportar_csv'} and r['admins'] == ['ti']
    hoje = datetime.now().strftime('%Y-%m-%d')
    assert c.get(f'/api/admin/acoes?inicio={hoje}&fim={hoje}').get_json()['total'] == 2
    assert c.get('/api/admin/acoes?inicio=2020-01-01&fim=2020-01-02').get_json()['total'] == 0
    assert c.get('/api/admin/acoes?alvo=turno').get_json()['total'] == 1
    assert c.get('/api/admin/acoes?inicio=ontem').status_code == 400


# --- limite por pessoa ---
def test_limite_proprio_bloqueia_so_a_pessoa(app_, monkeypatch):
    monkeypatch.setattr(app_.agente, 'responder', lambda *a, **k: ('ok', 'r', [], []))
    c = ti(app_)
    assert c.post('/api/usuarios/ana', json={'limite': '0,5'}, headers=c.h).status_code == 200
    assert c.post('/api/usuarios/bia', json={'limite': '2000'}, headers=c.h).status_code == 400
    turno('ana', 'x')   # US$ 1
    turno('bia', 'y')   # US$ 1 (limite US$ 4)
    ana, bia = entrar(app_, 'ana', 'senha-da-ana-123'), entrar(app_, 'bia', 'senha-da-bia-123')
    r = ana.post('/api/perguntar', json={'pergunta': 'oi'}, headers=ana.h)
    assert r.status_code == 429 and 'seu limite' in r.get_json()['erro']
    assert bia.post('/api/perguntar', json={'pergunta': 'oi'}, headers=bia.h).status_code == 202
    assert ana.get('/api/conversas?agente=vendas').get_json()['limite'] == 0.5
    lista = {u['login']: u for u in c.get('/api/usuarios').get_json()['usuarios']}
    assert lista['ana']['limite'] == 0.5 and lista['ana']['limite_proprio'] == 0.5
    assert lista['bia']['limite'] == 4 and lista['bia']['limite_proprio'] is None
    por = {u['login']: u for u in c.get('/api/uso').get_json()['por_usuario']}
    assert por['ana']['limite'] == 0.5 and por['bia']['limite'] == 4


# --- configurações ---
def test_config_precedencia_tela_ambiente_padrao(app_, monkeypatch):
    monkeypatch.delenv('CREDITO_MENSAL_USD')
    assert config_admin.numero('credito_mensal_usd') == (20.0, 'padrão')
    monkeypatch.setenv('CREDITO_MENSAL_USD', '55')
    assert config_admin.numero('credito_mensal_usd') == (55.0, 'ambiente')
    c = ti(app_)
    r = c.post('/api/admin/config', json={'credito_mensal_usd': '80,5', 'modelos': {'vendas': 'claude-sonnet-5-5'}},
               headers=c.h)
    assert r.status_code == 400 and 'senha' in r.get_json()['erro']   # pede a senha do admin
    r = c.post('/api/admin/config', json={'credito_mensal_usd': '80,5', 'modelos': {'vendas': 'claude-sonnet-5-5'},
                                          'senha_admin': SENHA_TI}, headers=c.h).get_json()
    assert r['numeros']['credito_mensal_usd']['valor'] == 80.5 and r['numeros']['credito_mensal_usd']['origem'] == 'tela'
    assert r['numeros']['credito_mensal_usd']['sem_tela'] == 55.0
    assert app_.credito_mensal() == 80.5
    assert app_.agente.modelo('vendas') == 'claude-sonnet-5-5' and app_.agente.modelo('financeiro') == 'claude-opus-5-5'
    feitas = {a['alvo']: a['detalhes'] for a in acoes(acao='config_alterar')}
    assert feitas == {'credito_mensal_usd': {'depois': 80.5}, 'modelo.vendas': {'depois': 'claude-sonnet-5-5'}}
    # vazio volta ao ambiente; modelo fora da lista é recusado
    c.post('/api/admin/config', json={'credito_mensal_usd': '', 'senha_admin': SENHA_TI}, headers=c.h)
    assert config_admin.numero('credito_mensal_usd') == (55.0, 'ambiente')
    r = c.post('/api/admin/config', json={'modelos': {'vendas': 'gpt-4'}, 'senha_admin': SENHA_TI}, headers=c.h)
    assert r.status_code == 400
    r = c.post('/api/admin/config', json={'credito_mensal_usd': '0', 'senha_admin': SENHA_TI}, headers=c.h)
    assert r.status_code == 400
    assert not (app_.config_admin.arquivo().parent / '.env').exists()


def test_config_e_rotas_novas_so_admin(app_):
    ana = entrar(app_, 'ana', 'senha-da-ana-123')
    for url in ('/api/admin/acoes', '/api/admin/config', '/api/admin/auditoria?termo=PAP0101',
                '/api/admin/auditoria/opcoes', '/api/admin/aviso'):
        assert ana.get(url).status_code == 403, url
    for url in ('/api/admin/config', '/api/admin/aviso', '/api/admin/aviso/encerrar', '/api/usuarios/lote',
                '/api/usuarios/bia/encerrar-sessoes'):
        assert ana.post(url, json={}, headers=ana.h).status_code == 403, url
    assert not acoes()


# --- encerrar sessões ---
def test_encerrar_sessoes_derruba_so_a_pessoa_certa(app_):
    ana1, ana2 = entrar(app_, 'ana', 'senha-da-ana-123'), entrar(app_, 'ana', 'senha-da-ana-123')
    bia = entrar(app_, 'bia', 'senha-da-bia-123')
    c = ti(app_)
    for x in (ana1, ana2, bia):
        assert x.get('/api/conversas?agente=vendas').status_code == 200
    hash_antes = app_.cadastro.todos()['ana']['senha_hash']
    assert c.post('/api/usuarios/ana/encerrar-sessoes', json={}, headers=c.h).status_code == 200
    assert ana1.get('/api/conversas?agente=vendas').status_code == 401
    assert ana2.get('/api/conversas?agente=vendas').status_code == 401
    assert bia.get('/api/conversas?agente=vendas').status_code == 200
    assert c.get('/api/usuarios').status_code == 200
    assert app_.cadastro.todos()['ana']['senha_hash'] == hash_antes      # a senha continua
    nova = entrar(app_, 'ana', 'senha-da-ana-123')                       # e entra de novo com ela
    assert nova.get('/api/conversas?agente=vendas').status_code == 200
    assert c.post('/api/usuarios/ti/encerrar-sessoes', json={}, headers=c.h).status_code == 400


# --- lote ---
def test_lote_nunca_desativa_o_proprio_admin(app_):
    c = ti(app_)
    r = c.post('/api/usuarios/lote', json={'logins': ['ana', 'ti'], 'acao': 'desativar'}, headers=c.h)
    assert r.status_code == 400 and 'seleção' in r.get_json()['erro']
    todos = app_.cadastro.todos()
    assert todos['ana']['ativo'] and todos['ti']['ativo']          # nada vale: tudo ou nada
    r = c.post('/api/usuarios/lote', json={'logins': ['ana', 'bia'], 'acao': 'desativar'}, headers=c.h)
    assert r.status_code == 200
    todos = app_.cadastro.todos()
    assert not todos['ana']['ativo'] and not todos['bia']['ativo'] and todos['ti']['ativo']
    assert sorted(a['alvo'] for a in acoes(acao='usuario_desativar')) == ['ana', 'bia']
    assert all(a['detalhes']['lote'] for a in acoes(acao='usuario_desativar'))


def test_lote_libera_e_tira_agente(app_):
    c = ti(app_)
    assert c.post('/api/usuarios/lote', json={'logins': ['ana', 'bia'], 'acao': 'liberar', 'agente': 'financeiro'},
                  headers=c.h).status_code == 200
    lista = {u['login']: u for u in c.get('/api/usuarios').get_json()['usuarios']}
    assert lista['ana']['acesso']['financeiro'] and lista['bia']['acesso']['financeiro']
    assert c.post('/api/usuarios/lote', json={'logins': ['bia'], 'acao': 'tirar', 'agente': 'vendas'},
                  headers=c.h).status_code == 200
    lista = {u['login']: u for u in c.get('/api/usuarios').get_json()['usuarios']}
    assert not lista['bia']['acesso']['vendas'] and lista['bia']['acesso']['financeiro']
    for ruim in ({'logins': ['ana'], 'acao': 'admin'}, {'logins': ['ninguem'], 'acao': 'desativar'},
                 {'logins': [], 'acao': 'desativar'}, {'logins': ['ana'], 'acao': 'liberar', 'agente': 'xyz'}):
        assert c.post('/api/usuarios/lote', json=ruim, headers=c.h).status_code == 400, ruim
    assert len(acoes(acao='agente_liberar')) == 2 and len(acoes(acao='agente_tirar')) == 1


# --- auditoria ---
def test_quem_consultou_acha_com_e_sem_pontuacao_e_registra_a_busca(app_):
    t1 = turno('ana', 'estoque do produto PAP-0101')
    registro.registrar_ferramenta(t1, 'ana', 'localizar_venda', {'produto': 'PAP-0101'}, None, 120)
    t2 = turno('bia', 'faturamento do cliente')
    registro.registrar_ferramenta(t2, 'bia', 'buscar_cliente', {'busca': '12.345.678/0001-90'}, None, 80)
    registro.registrar_ferramenta(t2, 'bia', 'localizar_venda', {'produto': 'CAN-9999'}, 'falhou', 80)
    c = ti(app_)
    r = c.get('/api/admin/auditoria?termo=pap0101').get_json()
    assert r['total'] == 1 and r['resultados'][0]['login'] == 'ana' and r['resultados'][0]['turno_id'] == t1
    assert r['resultados'][0]['nome'] == 'Ana' and r['resultados'][0]['agente'] == 'vendas'
    assert c.get('/api/admin/auditoria?termo=12345678000190').get_json()['total'] == 1
    assert c.get('/api/admin/auditoria?termo=12.345.678/0001-90&pessoa=ana').get_json()['total'] == 0
    assert c.get('/api/admin/auditoria?termo=CAN9999&ferramenta=localizar_venda').get_json()['resultados'][0]['ok'] is False
    assert c.get('/api/admin/auditoria?termo=a.b').status_code == 400
    assert c.get('/api/admin/auditoria?termo=pap0101&inicio=2020-01-01&fim=2020-01-31').get_json()['total'] == 0
    buscas = acoes(acao='auditoria_buscar')
    assert len(buscas) == 5 and buscas[-1]['alvo'] == 'pap0101' and buscas[-1]['detalhes']['achados'] == 1


def test_auditoria_403_para_quem_nao_e_admin(app_):
    ana = entrar(app_, 'ana', 'senha-da-ana-123')
    assert ana.get('/api/admin/auditoria?termo=PAP0101').status_code == 403
    assert not acoes()


def test_quem_consultou_termo_com_curinga_nao_vira_like_solto(app_):
    t = turno('ana', 'x')
    registro.registrar_ferramenta(t, 'ana', 'localizar_venda', {'produto': 'PAP0101'}, None, 10)
    hoje = datetime.now().strftime('%Y-%m-%d')
    assert registro.quem_consultou('%%%', hoje, hoje)[1] == 0
    assert registro.quem_consultou('P_P0', hoje, hoje)[1] == 0   # _ é letra, não curinga


# --- aviso para todos ---
def _validade(horas):
    return (datetime.now() + timedelta(hours=horas)).strftime('%Y-%m-%dT%H:%M')


def test_aviso_geral_publica_troca_e_some_quando_vence(app_):
    c = ti(app_)
    ana = entrar(app_, 'ana', 'senha-da-ana-123')
    assert ana.get('/api/aviso-geral').get_json() == {'aviso': None}
    r = c.post('/api/admin/aviso', json={'texto': '  ERP   parado <b>às 18h</b> ', 'nivel': 'atencao',
                                         'valido_ate': _validade(2)}, headers=c.h)
    assert r.status_code == 201
    a = ana.get('/api/aviso-geral').get_json()['aviso']
    assert a['texto'] == 'ERP parado <b>às 18h</b>' and a['nivel'] == 'atencao'   # texto puro; a tela não interpreta
    primeiro = a['id']
    c.post('/api/admin/aviso', json={'texto': 'Outro', 'nivel': 'info', 'valido_ate': _validade(1)}, headers=c.h)
    a = ana.get('/api/aviso-geral').get_json()['aviso']
    assert a['id'] != primeiro and a['texto'] == 'Outro'                            # id novo: quem fechou vê de novo
    # vencido some para todos (o admin ainda vê, marcado como vencido)
    with registro.conexao() as conn:
        conn.execute('UPDATE avisos_gerais SET valido_ate = ? WHERE id = ?',
                     ((datetime.now() - timedelta(minutes=1)).strftime('%Y-%m-%d %H:%M:%S'), a['id']))
    assert ana.get('/api/aviso-geral').get_json() == {'aviso': None}
    assert c.get('/api/admin/aviso').get_json()['aviso']['vencido'] is True
    assert c.post('/api/admin/aviso/encerrar', json={}, headers=c.h).status_code == 200
    assert c.get('/api/admin/aviso').get_json()['aviso'] is None
    assert [x['acao'] for x in reversed(acoes())] == ['aviso_publicar', 'aviso_publicar', 'aviso_encerrar']


def test_aviso_geral_valida(app_):
    c = ti(app_)
    for ruim in ({'texto': '', 'nivel': 'info', 'valido_ate': _validade(1)},
                 {'texto': 'x' * 281, 'nivel': 'info', 'valido_ate': _validade(1)},
                 {'texto': 'oi', 'nivel': 'urgente', 'valido_ate': _validade(1)},
                 {'texto': 'oi', 'nivel': 'info', 'valido_ate': _validade(-1)},
                 {'texto': 'oi', 'nivel': 'info', 'valido_ate': _validade(24 * 100)},
                 {'texto': 'oi', 'nivel': 'info', 'valido_ate': 'amanhã'}):
        assert c.post('/api/admin/aviso', json=ruim, headers=c.h).status_code == 400, ruim
    assert c.post('/api/admin/aviso/encerrar', json={}, headers=c.h).status_code == 400


def test_migracao_idempotente():
    registro.iniciar()
    registro.iniciar()
    with registro.conexao() as conn:
        tabelas = {l[0] for l in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'acoes_admin', 'avisos_gerais'} <= tabelas
