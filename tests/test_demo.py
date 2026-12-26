"""O modo demonstração sobe e responde sem rede, sem chave e sem ler o .env. Roda num processo à parte, com os
sockets bloqueados: qualquer tentativa de conexão derruba o teste."""
import os
import subprocess
import sys

from conftest import RAIZ

CODIGO = r'''
import os, re, socket, sys, tempfile, time


def bloqueado(*a, **k):
    raise AssertionError('tentou usar a rede')


socket.socket.connect = socket.socket.connect_ex = socket.create_connection = socket.getaddrinfo = bloqueado
sys.path.insert(0, os.getcwd())
import demo
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as pasta:
    app = demo.preparar(pasta)
    assert 'ANTHROPIC_API_KEY' not in os.environ and 'DB_SERVER' not in os.environ
    c = app.test_client()
    assert 'modelo simulado' in c.get('/login').get_data(as_text=True)
    with c.session_transaction() as s:
        csrf = s['csrf']
    assert c.post('/login', data={'usuario': 'visitante', 'senha': 'demonstracao', 'csrf': csrf}).status_code == 302
    with c.session_transaction() as s:
        h = {'X-CSRF-Token': s['csrf']}

    def perguntar(agente, texto):
        r = c.post('/api/perguntar', json={'pergunta': texto, 'agente': agente}, headers=h)
        assert r.status_code == 202, r.get_json()
        for _ in range(200):
            t = c.get(f"/api/turnos/{r.get_json()['turno_id']}").get_json()
            if t['status'] != 'andando':
                assert t['status'] == 'ok', t
                return t
            time.sleep(0.05)
        raise AssertionError('não terminou')

    t = perguntar('vendas', 'Quais vendas estão atrasadas?')
    assert 'vendas atrasadas' in t['resposta'] and t['consultas'][0]['ferramenta'] == 'vendas_atrasadas'
    assert t['consultas'][0]['ok'] and t['custo_usd'] > 0
    t = perguntar('financeiro', 'Cobranças em aberto do cliente Aurora')
    assert [x['ferramenta'] for x in t['consultas']] == ['buscar_cliente', 'cobrancas_em_aberto']
    t = perguntar('vendas', 'Estoque do produto toner na base sul')
    assert not t['consultas'][0]['ok'] and 'não tem controle de estoque' in t['resposta']
    uso = c.get('/api/uso').get_json()
    assert uso['pedidos'] and uso['erradas'] and uso['por_usuario']
    assert c.get('/api/uso/analise').status_code == 200 and c.get('/uso').status_code == 200
print('DEMO OK')
'''


def test_demonstracao_sobe_e_responde_sem_rede(tmp_path):
    ambiente = os.environ | {'ANTHROPIC_API_KEY': 'nao-pode-ser-usada', 'DB_SERVER': 'nao-pode-ser-usado', 'PYTHONUTF8': '1'}
    ambiente.pop('DEMO_SENHA', None)
    r = subprocess.run([sys.executable, '-c', CODIGO], cwd=RAIZ, env=ambiente, capture_output=True, text=True,
                       encoding='utf-8', timeout=240)
    assert r.returncode == 0 and 'DEMO OK' in r.stdout, r.stdout + r.stderr


def test_cada_atalho_da_tela_tem_resposta_simulada(tmp_path):
    """Os atalhos que enviam a pergunta escolhem a mesma ferramenta que o atalho declara."""
    import agente
    import demo_modelo
    for a in agente.AGENTES.values():
        nomes = {d['name'] for d in a.definicoes}
        for _, itens in a.atalhos:
            for atalho in itens:
                if not atalho.preencher:
                    assert demo_modelo.escolher(atalho.texto, nomes)[0] in atalho.ferramentas, atalho.texto
