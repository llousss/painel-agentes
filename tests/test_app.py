import json
import time

import pytest
from werkzeug.security import generate_password_hash


@pytest.fixture
def app_(ambiente, monkeypatch):
    (ambiente / 'usuarios.json').write_text(json.dumps({'usuarios': [
        {'login': 'ana', 'nome': 'Ana', 'ativo': True, 'admin': False, 'senha_hash': generate_password_hash('senha-da-ana-123')},
        {'login': 'ti', 'nome': 'TI', 'ativo': True, 'admin': True, 'senha_hash': generate_password_hash('senha-do-ti-1234')},
    ]}), encoding='utf-8')
    import app as modulo
    modulo.app.config['TESTING'] = True
    modulo._falhas.clear()
    return modulo


def entrar(cliente, login, senha):
    cliente.get('/login')
    with cliente.session_transaction() as s:
        csrf = s['csrf']
    resp = cliente.post('/login', data={'usuario': login, 'senha': senha, 'csrf': csrf})
    with cliente.session_transaction() as s:
        return resp, s.get('csrf')


def esperar(cliente, turno_id, csrf):
    for _ in range(100):
        r = cliente.get(f'/api/turnos/{turno_id}').get_json()
        if r['status'] != 'andando':
            return r
        time.sleep(0.05)
    raise AssertionError('turno não terminou')


def test_sem_login_vai_para_o_login(app_):
    c = app_.app.test_client()
    assert c.get('/').status_code == 302
    assert c.get('/api/conversas').status_code == 401


def test_senha_errada(app_, monkeypatch):
    monkeypatch.setattr(app_.time, 'sleep', lambda s: None)
    c = app_.app.test_client()
    resp, _ = entrar(c, 'ana', 'errada')
    assert 'incorretos' in resp.get_data(as_text=True)


def test_pergunta_completa_e_isolada_por_usuario(app_, monkeypatch):
    def responder(agente_, conversa, turno, login, pergunta, historico, progresso=None, cliente=None, **k):
        progresso('Consultando: localizar venda')
        import registro
        registro.registrar_uso(turno, login, 'vendas', 'claude-opus-5-5', 100, 0, 1000, 200)
        return 'ok', f'Resposta para {pergunta}', [{'ferramenta': 'localizar_venda', 'entrada': {}, 'ok': True}], [
            {'role': 'user', 'content': [{'type': 'text', 'text': pergunta}]},
            {'role': 'assistant', 'content': [{'type': 'text', 'text': 'r'}]}]
    monkeypatch.setattr(app_.agente, 'responder', responder)
    c = app_.app.test_client()
    resp, csrf = entrar(c, 'ana', 'senha-da-ana-123')
    assert resp.status_code == 302
    assert c.post('/api/perguntar', json={'pergunta': 'oi'}).status_code == 403  # sem CSRF
    r = c.post('/api/perguntar', json={'pergunta': 'onde está a venda 10234?'}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 202
    dados = r.get_json()
    fim = esperar(c, dados['turno_id'], csrf)
    assert fim['status'] == 'ok' and fim['resposta'] == 'Resposta para onde está a venda 10234?'
    assert fim['custo_usd'] > 0
    conversas = c.get('/api/conversas').get_json()
    assert conversas['conversas'][0]['titulo'] == 'onde está a venda 10234?'
    # continua na mesma conversa
    r2 = c.post('/api/perguntar', json={'pergunta': 'e agora?', 'conversa_id': dados['conversa_id']},
                headers={'X-CSRF-Token': csrf}).get_json()
    esperar(c, r2['turno_id'], csrf)
    assert len(c.get(f"/api/conversas/{dados['conversa_id']}").get_json()['turnos']) == 2
    # outro usuário não vê
    c2 = app_.app.test_client()
    _, csrf2 = entrar(c2, 'ti', 'senha-do-ti-1234')
    assert c2.get(f"/api/conversas/{dados['conversa_id']}").status_code == 404
    assert c2.get(f"/api/turnos/{dados['turno_id']}").status_code == 404
    assert c2.post('/api/perguntar', json={'pergunta': 'x', 'conversa_id': dados['conversa_id']},
                   headers={'X-CSRF-Token': csrf2}).status_code == 404


def test_indisponivel_vira_resposta_de_erro(app_):
    c = app_.app.test_client()
    _, csrf = entrar(c, 'ana', 'senha-da-ana-123')
    r = c.post('/api/perguntar', json={'pergunta': 'oi'}, headers={'X-CSRF-Token': csrf}).get_json()
    fim = esperar(c, r['turno_id'], csrf)
    assert fim['status'] == 'erro' and 'chave da API' in fim['resposta']


def test_limites(app_, monkeypatch):
    c = app_.app.test_client()
    _, csrf = entrar(c, 'ana', 'senha-da-ana-123')
    import registro
    conversa = registro.criar_conversa('ana', 'vendas', 'x')
    turno = registro.abrir_turno(conversa, 'ana', 'x')
    registro.registrar_uso(turno, 'ana', 'vendas', 'claude-opus-5-5', 0, 0, 0, 300_000)  # US$ 6
    r = c.post('/api/perguntar', json={'pergunta': 'oi'}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 429 and 'seu limite' in r.get_json()['erro']
    monkeypatch.setenv('CREDITO_MENSAL_USD', '5')
    r = c.post('/api/perguntar', json={'pergunta': 'oi'}, headers={'X-CSRF-Token': csrf})
    assert 'crédito' in r.get_json()['erro']
    assert c.post('/api/perguntar', json={'pergunta': ''}, headers={'X-CSRF-Token': csrf}).status_code == 400


def test_uso_so_para_admin(app_):
    c = app_.app.test_client()
    entrar(c, 'ana', 'senha-da-ana-123')
    assert c.get('/uso').status_code == 403
    assert c.get('/api/uso').status_code == 403
    c2 = app_.app.test_client()
    entrar(c2, 'ti', 'senha-do-ti-1234')
    assert c2.get('/uso').status_code == 200
    dados = c2.get('/api/uso').get_json()
    assert dados['credito_mensal'] == 30 and dados['modelo'] == 'claude-opus-5-5'


def test_cabecalhos_de_seguranca(app_):
    r = app_.app.test_client().get('/login')
    assert "script-src 'self'" in r.headers['Content-Security-Policy']
    assert r.headers['X-Frame-Options'] == 'DENY'


def test_resposta_errada_marca_desfaz_e_aparece_no_uso(app_, monkeypatch):
    monkeypatch.setattr(app_.agente, 'responder', lambda *a, **k: (
        'ok', 'São 38 vendas', [], [{'role': 'user', 'content': [{'type': 'text', 'text': 'x'}]},
                                       {'role': 'assistant', 'content': [{'type': 'text', 'text': 'r'}]}]))
    c = app_.app.test_client()
    _, csrf = entrar(c, 'ana', 'senha-da-ana-123')
    h = {'X-CSRF-Token': csrf}
    r = c.post('/api/perguntar', json={'pergunta': 'quantas em separação?'}, headers=h).get_json()
    fim = esperar(c, r['turno_id'], csrf)
    assert fim['id'] == r['turno_id'] and fim['errada'] is False
    url = f"/api/turnos/{r['turno_id']}/avaliacao"
    assert c.post(url, json={'errada': True, 'comentario': '  o certo é   31 '}).status_code == 403  # sem CSRF
    assert c.post(url, json={'errada': True, 'comentario': '  o certo é   31 '}, headers=h).get_json() == \
        {'errada': True, 'comentario_erro': 'o certo é 31', 'anexos': [], 'correcao': None, 'correcao_em': None}
    turno = c.get(f"/api/conversas/{r['conversa_id']}").get_json()['turnos'][0]
    assert turno['errada'] is True and turno['comentario_erro'] == 'o certo é 31'

    c2 = app_.app.test_client()
    _, csrf2 = entrar(c2, 'ti', 'senha-do-ti-1234')
    assert c2.post(url, json={'errada': False}, headers={'X-CSRF-Token': csrf2}).status_code == 404  # turno de outra pessoa
    errada = c2.get('/api/uso').get_json()['erradas'][0]
    assert errada['nome'] == 'Ana' and errada['comentario'] == 'o certo é 31' and errada['resposta'] == 'São 38 vendas'

    assert c.post(url, json={'errada': False}, headers=h).get_json() == {'errada': False, 'anexos': []}
    assert c2.get('/api/uso').get_json()['erradas'] == []


def test_agente_restrito_so_para_quem_foi_liberado(app_, monkeypatch, ambiente):
    class Restrito(type(app_.agente.AGENTES['vendas'])):
        nome, titulo, restrito, rotulos = 'financeiro', 'Financeiro', True, {'contas': 'Contas'}
    monkeypatch.setitem(app_.agente.AGENTES, 'financeiro', Restrito())
    monkeypatch.setattr(app_.agente, 'responder', lambda a, *x, **k: (
        'ok', f'resposta do {a.nome}', [], [{'role': 'user', 'content': [{'type': 'text', 'text': 'x'}]},
                                          {'role': 'assistant', 'content': [{'type': 'text', 'text': 'r'}]}]))
    c = app_.app.test_client()
    _, csrf = entrar(c, 'ana', 'senha-da-ana-123')
    h = {'X-CSRF-Token': csrf}
    assert 'Financeiro' not in c.get('/agente/vendas').get_data(as_text=True)
    assert c.get('/agente/financeiro').status_code == 404
    assert c.get('/api/conversas?agente=financeiro').status_code == 404
    assert c.post('/api/perguntar', json={'pergunta': 'saldo?', 'agente': 'financeiro'}, headers=h).status_code == 404

    import usuarios
    usuarios.executar('agentes', 'ana', 'financeiro')
    pagina = c.get('/agente/financeiro').get_data(as_text=True)
    assert 'Financeiro' in pagina and '"contas": "Contas"' in pagina
    r = c.post('/api/perguntar', json={'pergunta': 'saldo?', 'agente': 'financeiro'}, headers=h).get_json()
    assert esperar(c, r['turno_id'], csrf)['resposta'] == 'resposta do financeiro'
    # a conversa do financeiro não continua no agente de vendas nem aparece na lista dele
    assert c.post('/api/perguntar', json={'pergunta': 'e agora?', 'conversa_id': r['conversa_id']},
                  headers=h).status_code == 404
    assert c.get('/api/conversas?agente=vendas').get_json()['conversas'] == []
    assert len(c.get('/api/conversas?agente=financeiro').get_json()['conversas']) == 1

    usuarios.executar('agentes', 'ana', '-')
    assert c.get(f"/api/conversas/{r['conversa_id']}").status_code == 404  # tirou o acesso: some também o histórico
    assert c.get('/').headers['Location'].endswith('/agente/vendas')


def _trocar(cliente, atual, nova, confirma=None):
    with cliente.session_transaction() as s:
        csrf = s['csrf']
    return cliente.post('/conta/senha', data={'csrf': csrf, 'atual': atual, 'nova': nova,
                                              'confirma': nova if confirma is None else confirma})


def test_login_refaz_hash_antigo(app_):
    import usuarios
    c = app_.app.test_client()
    resp, _ = entrar(c, 'ana', 'senha-da-ana-123')
    assert resp.status_code == 302
    assert usuarios.todos()['ana']['senha_hash'].startswith(usuarios.METODO_HASH + '$')
    assert c.get('/api/conversas').status_code == 200  # a sessão continua válida depois do hash refeito


def test_alterar_senha(app_, monkeypatch):
    monkeypatch.setattr(app_.time, 'sleep', lambda s: None)
    c, outra = app_.app.test_client(), app_.app.test_client()
    entrar(c, 'ana', 'senha-da-ana-123')
    entrar(outra, 'ana', 'senha-da-ana-123')
    assert 'Senha atual' in c.get('/conta/senha').get_data(as_text=True)
    assert 'não confere' in _trocar(c, 'errada', 'girassol-azul').get_data(as_text=True)
    assert 'não são iguais' in _trocar(c, 'senha-da-ana-123', 'girassol-azul', 'outra').get_data(as_text=True)
    assert 'fácil de adivinhar' in _trocar(c, 'senha-da-ana-123', '12345678').get_data(as_text=True)
    assert 'Senha alterada' in _trocar(c, 'senha-da-ana-123', 'girassol-azul').get_data(as_text=True)
    assert c.get('/api/conversas').status_code == 200      # esta sessão continua
    assert outra.get('/api/conversas').status_code == 401  # a outra sai
    novo = app_.app.test_client()
    assert entrar(novo, 'ana', 'senha-da-ana-123')[0].status_code == 200  # a antiga não entra mais
    assert entrar(novo, 'ana', 'girassol-azul')[0].status_code == 302


def test_alterar_senha_bloqueia_depois_de_5_erros(app_, monkeypatch):
    monkeypatch.setattr(app_.time, 'sleep', lambda s: None)
    c = app_.app.test_client()
    entrar(c, 'ana', 'senha-da-ana-123')
    for _ in range(5):
        _trocar(c, 'errada', 'girassol-azul')
    assert 'Muitas tentativas' in _trocar(c, 'senha-da-ana-123', 'girassol-azul').get_data(as_text=True)


def test_tirar_vendas_de_um_usuario(app_, monkeypatch):
    import usuarios
    c = app_.app.test_client()
    _, csrf = entrar(c, 'ana', 'senha-da-ana-123')
    usuarios.executar('agentes', 'ana', '-vendas')
    assert c.get('/agente/vendas').status_code == 404
    assert c.get('/api/conversas?agente=vendas').status_code == 404
    assert c.post('/api/perguntar', json={'pergunta': 'x'}, headers={'X-CSRF-Token': csrf}).status_code == 404
    r = c.get('/')
    assert r.status_code == 403 and 'Nenhum agente liberado' in r.get_data(as_text=True)
    usuarios.executar('agentes', 'ana', 'financeiro,-vendas')  # só o financeiro
    assert c.get('/').headers['Location'].endswith('/agente/financeiro')
    usuarios.executar('agentes', 'ana', '-')  # volta ao padrão
    assert c.get('/').headers['Location'].endswith('/agente/vendas')


# --- gestão de usuários pela tela Uso e custos ---
def _post(cliente, url, csrf, corpo):
    return cliente.post(url, json=corpo, headers={'X-CSRF-Token': csrf})


def test_gestao_de_usuarios_so_para_admin(app_):
    c = app_.app.test_client()
    _, csrf = entrar(c, 'ana', 'senha-da-ana-123')
    assert c.get('/api/usuarios').status_code == 403
    assert _post(c, '/api/usuarios', csrf, {'login': 'zeca', 'nome': 'Zeca', 'senha': 'outra-senha-99'}).status_code == 403
    assert _post(c, '/api/usuarios/ti', csrf, {'admin': False}).status_code == 403
    assert _post(c, '/api/usuarios/ti/remover', csrf, {}).status_code == 403


def test_criar_usuario_com_senha_provisoria(app_):
    adm = app_.app.test_client()
    _, csrf = entrar(adm, 'ti', 'senha-do-ti-1234')
    r = _post(adm, '/api/usuarios', csrf, {'login': 'Zeca', 'nome': 'Zeca Silva', 'senha': 'provis-0rio-77',
                                           'acesso': {'vendas': False, 'financeiro': True}})
    assert r.status_code == 201, r.get_json()
    zeca = next(u for u in r.get_json()['usuarios'] if u['login'] == 'zeca')
    assert zeca['trocar_senha'] and zeca['acesso'] == {'vendas': False, 'financeiro': True} and not zeca['admin']
    assert _post(adm, '/api/usuarios', csrf, {'login': 'zeca', 'nome': 'Z', 'senha': 'provis-0rio-77'}).status_code == 400

    c = app_.app.test_client()
    resp, csrf_z = entrar(c, 'zeca', 'provis-0rio-77')
    assert resp.headers['Location'].endswith('/conta/senha')
    assert c.get('/').headers['Location'].endswith('/conta/senha')
    assert c.get('/api/conversas?agente=financeiro').status_code == 403
    assert 'senha provisória' in c.get('/conta/senha').get_data(as_text=True)
    c.post('/conta/senha', data={'atual': 'provis-0rio-77', 'nova': 'minha-senha-nova', 'confirma': 'minha-senha-nova',
                                 'csrf': csrf_z})
    assert c.get('/api/conversas?agente=financeiro').status_code == 200
    assert c.get('/api/conversas?agente=vendas').status_code == 404
    import usuarios
    assert usuarios.publicos()[-1]['trocar_senha'] is False


def test_editar_admin_agentes_e_desativar(app_):
    adm = app_.app.test_client()
    _, csrf = entrar(adm, 'ti', 'senha-do-ti-1234')
    ana = app_.app.test_client()
    entrar(ana, 'ana', 'senha-da-ana-123')
    assert ana.get('/api/conversas?agente=financeiro').status_code == 404

    r = _post(adm, '/api/usuarios/ana', csrf, {'nome': 'Ana Souza', 'acesso': {'financeiro': True}})
    u = next(x for x in r.get_json()['usuarios'] if x['login'] == 'ana')
    assert u['nome'] == 'Ana Souza' and u['acesso'] == {'vendas': True, 'financeiro': True}
    assert ana.get('/api/conversas?agente=financeiro').status_code == 200

    assert _post(adm, '/api/usuarios/ana', csrf, {'admin': True, 'senha_admin': 'errada'}).status_code == 400
    r = _post(adm, '/api/usuarios/ana', csrf, {'admin': True, 'senha_admin': 'senha-do-ti-1234'})
    assert next(x for x in r.get_json()['usuarios'] if x['login'] == 'ana')['admin'] is True
    assert ana.get('/api/usuarios').status_code == 200
    _post(adm, '/api/usuarios/ana', csrf, {'admin': False})
    assert ana.get('/api/usuarios').status_code == 403

    _post(adm, '/api/usuarios/ana', csrf, {'ativo': False})
    assert ana.get('/api/conversas').status_code == 401  # saiu na hora
    r = _post(adm, '/api/usuarios/ana', csrf, {'ativo': True})
    assert next(x for x in r.get_json()['usuarios'] if x['login'] == 'ana')['ativo'] is True

    assert _post(adm, '/api/usuarios/ana', csrf, {'acesso': {'xyz': True}}).status_code == 400
    assert _post(adm, '/api/usuarios/ana', csrf, {'admin': 'sim'}).status_code == 400
    assert _post(adm, '/api/usuarios/ana', csrf, {'nome': '  '}).status_code == 400
    assert _post(adm, '/api/usuarios/ninguem', csrf, {'nome': 'X'}).status_code == 404


def test_admin_nao_mexe_na_propria_conta(app_):
    adm = app_.app.test_client()
    _, csrf = entrar(adm, 'ti', 'senha-do-ti-1234')
    for url, corpo in (('/api/usuarios/ti', {'admin': False}), ('/api/usuarios/ti', {'ativo': False}),
                       ('/api/usuarios/ti/senha', {'senha': 'outra-senha-99'}), ('/api/usuarios/ti/remover', {})):
        assert _post(adm, url, csrf, corpo).status_code == 400, url
    assert _post(adm, '/api/usuarios/ti', csrf, {'nome': 'Equipe de TI'}).status_code == 200


def test_redefinir_senha_derruba_a_sessao(app_):
    adm = app_.app.test_client()
    _, csrf = entrar(adm, 'ti', 'senha-do-ti-1234')
    ana = app_.app.test_client()
    entrar(ana, 'ana', 'senha-da-ana-123')
    assert _post(adm, '/api/usuarios/ana/senha', csrf, {'senha': 'curta'}).status_code == 400
    assert _post(adm, '/api/usuarios/ana/senha', csrf, {'senha': 'nova-provisoria-1'}).status_code == 200
    assert ana.get('/api/conversas').status_code == 401
    resp, _ = entrar(ana, 'ana', 'nova-provisoria-1')
    assert resp.headers['Location'].endswith('/conta/senha')


def test_remover_e_login_com_historico_nao_volta(app_):
    import registro
    registro.criar_conversa('ana', 'vendas', 'teste')
    adm = app_.app.test_client()
    _, csrf = entrar(adm, 'ti', 'senha-do-ti-1234')
    r = _post(adm, '/api/usuarios/ana/remover', csrf, {})
    assert r.status_code == 200 and [u['login'] for u in r.get_json()['usuarios']] == ['ti']
    r = _post(adm, '/api/usuarios', csrf, {'login': 'ana', 'nome': 'Outra Ana', 'senha': 'provis-0rio-77'})
    assert r.status_code == 400 and 'conversas gravadas' in r.get_json()['erro']


def test_bases_pela_tela_e_na_pergunta(app_, monkeypatch):
    monkeypatch.setenv('DB_BASES', 'MATRIZ=erp_matriz;NORTE=erp_norte;SUL=erp_sul')
    recebido = {}

    def responder(agente_, conversa, turno, login, pergunta, historico, progresso=None, bases_pessoa=None, **k):
        recebido['bases'] = bases_pessoa
        return 'ok', 'r', [], [{'role': 'user', 'content': [{'type': 'text', 'text': 'x'}]},
                               {'role': 'assistant', 'content': [{'type': 'text', 'text': 'r'}]}]
    monkeypatch.setattr(app_.agente, 'responder', responder)
    adm = app_.app.test_client()
    _, csrf_adm = entrar(adm, 'ti', 'senha-do-ti-1234')
    d = adm.get('/api/usuarios').get_json()
    assert [b['nome'] for b in d['bases']] == ['MATRIZ', 'NORTE', 'SUL']
    ana = next(u for u in d['usuarios'] if u['login'] == 'ana')
    assert ana['bases'] == {'MATRIZ': True, 'NORTE': False, 'SUL': False} and ana['base'] == 'MATRIZ'
    assert _post(adm, '/api/usuarios/ana', csrf_adm, {'base': 'SUL'}).status_code == 400  # não liberada
    r = _post(adm, '/api/usuarios/ana', csrf_adm, {'bases': {'MATRIZ': True, 'NORTE': True, 'SUL': False}, 'base': 'NORTE'})
    assert r.status_code == 200
    ana = next(u for u in r.get_json()['usuarios'] if u['login'] == 'ana')
    assert ana['bases']['NORTE'] and ana['base'] == 'NORTE'

    c = app_.app.test_client()
    _, csrf = entrar(c, 'ana', 'senha-da-ana-123')
    assert 'Base Norte (+ Matriz)' in c.get('/agente/vendas').get_data(as_text=True)
    t = c.post('/api/perguntar', json={'pergunta': 'oi'}, headers={'X-CSRF-Token': csrf}).get_json()
    esperar(c, t['turno_id'], csrf)
    assert recebido['bases'] == (['MATRIZ', 'NORTE'], 'NORTE')


# --- tela Uso e custos: previsão, scripts à parte e "conferida" ---
def test_uso_previsao_scripts_e_sem_uso(app_):
    import registro
    turno = registro.abrir_turno(registro.criar_conversa('ana', 'vendas', 'x'), 'ana', 'x')
    registro.registrar_uso(turno, 'ana', 'vendas', 'claude-opus-5-5', 0, 0, 0, 50_000)          # US$ 1 da Ana hoje
    t2 = registro.abrir_turno(registro.criar_conversa('comparacao', 'vendas', 'y'), 'comparacao', 'y')
    registro.registrar_uso(t2, 'comparacao', 'vendas', 'claude-opus-5-5', 0, 0, 0, 500_000)    # US$ 10 de script
    c = app_.app.test_client()
    entrar(c, 'ti', 'senha-do-ti-1234')
    d = c.get('/api/uso').get_json()
    assert d['gasto_mes'] == 11
    p = d['previsao']
    assert p['ritmo_dia'] == 1                                   # script fica fora do ritmo
    assert p['valor'] == 11 + p['dias_restantes']
    script = next(u for u in d['por_usuario'] if u['login'] == 'comparacao')
    assert script['sistema'] is True and script['nome'] == 'Comparação de modelos'
    assert d['sem_uso'] == ['TI'] and len(d['por_dia']) == 2


def test_uso_previsao_avisa_quando_o_credito_vai_acabar(app_, monkeypatch):
    import registro
    monkeypatch.setenv('CREDITO_MENSAL_USD', '2')
    turno = registro.abrir_turno(registro.criar_conversa('ana', 'vendas', 'x'), 'ana', 'x')
    registro.registrar_uso(turno, 'ana', 'vendas', 'claude-opus-5-5', 0, 0, 0, 50_000)          # US$ 1/dia
    c = app_.app.test_client()
    entrar(c, 'ti', 'senha-do-ti-1234')
    p = c.get('/api/uso').get_json()['previsao']
    if p['dias_restantes'] >= 1:
        from datetime import date, timedelta
        assert p['esgota_em'] == (date.today() + timedelta(days=2)).isoformat()


def test_conferir_errada(app_, monkeypatch):
    monkeypatch.setattr(app_.agente, 'responder', lambda *a, **k: (
        'ok', 'São 38', [], [{'role': 'user', 'content': [{'type': 'text', 'text': 'x'}]},
                             {'role': 'assistant', 'content': [{'type': 'text', 'text': 'r'}]}]))
    c = app_.app.test_client()
    _, csrf = entrar(c, 'ana', 'senha-da-ana-123')
    r = c.post('/api/perguntar', json={'pergunta': 'quantos?'}, headers={'X-CSRF-Token': csrf}).get_json()
    esperar(c, r['turno_id'], csrf)
    c.post(f"/api/turnos/{r['turno_id']}/avaliacao", json={'errada': True, 'comentario': 'a'}, headers={'X-CSRF-Token': csrf})
    assert c.post(f"/api/uso/errada/{r['turno_id']}/conferida", json={}, headers={'X-CSRF-Token': csrf}).status_code == 403

    adm = app_.app.test_client()
    _, csrf2 = entrar(adm, 'ti', 'senha-do-ti-1234')
    h = {'X-CSRF-Token': csrf2}
    assert adm.post(f"/api/uso/errada/{r['turno_id']}/conferida", json={}).status_code == 403     # sem CSRF
    assert adm.post(f"/api/uso/errada/{r['turno_id']}/conferida", json={}, headers=h).get_json() == {'conferida': True}
    assert adm.get('/api/uso').get_json()['erradas'][0]['conferida_em']
    assert adm.post('/api/uso/errada/999/conferida', json={}, headers=h).status_code == 404
    assert adm.post('/api/uso/sugestao/1/conferida', json={}, headers=h).status_code == 404       # virou a fila de pedidos
    # desfazer, e marcar de novo como errada volta para conferir
    assert adm.post(f"/api/uso/errada/{r['turno_id']}/conferida", json={'conferida': False}, headers=h).get_json() == {'conferida': False}
    adm.post(f"/api/uso/errada/{r['turno_id']}/conferida", json={}, headers=h)
    c.post(f"/api/turnos/{r['turno_id']}/avaliacao", json={'errada': True, 'comentario': 'b'}, headers={'X-CSRF-Token': csrf})
    assert adm.get('/api/uso').get_json()['erradas'][0]['conferida_em'] is None
