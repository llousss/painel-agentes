import json
import subprocess
import sys

import pytest

import usuarios


def test_admin_so_pela_linha_de_comando():
    usuarios.executar('criar', 'ana', 'Ana', 'senha-longa-123')
    assert usuarios.publicos()[0]['admin'] is False
    usuarios.executar('admin', 'ana')
    assert usuarios.publicos()[0]['admin'] is True
    usuarios.executar('comum', 'ana')
    assert usuarios.publicos()[0]['admin'] is False


def test_modo_json_recusa_admin(ambiente):
    usuarios.executar('criar', 'ana', 'Ana', 'senha-longa-123')
    r = subprocess.run([sys.executable, 'usuarios.py', 'json'], input=json.dumps({'acao': 'admin', 'login': 'ana'}),
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
                       cwd=usuarios.BASE_DIR)
    assert r.returncode == 2 and json.loads(r.stdout)['ok'] is False


def test_senha_curta():
    with pytest.raises(usuarios.Recusado):
        usuarios.executar('criar', 'ana', 'Ana', 'curta')


@pytest.mark.parametrize('senha', ['girassol', 'Verde#2026', ('ab1' * 43)[:128]])
def test_senha_aceita(senha):
    usuarios.validar_senha(senha, 'ana')


@pytest.mark.parametrize('senha', ['abc1234', '12345678', 'aaaaaaaa', 'Senha1234', 'Rafael-2026', ('ab1' * 43)[:129] + 'z'])
def test_senha_recusada(senha):
    with pytest.raises(usuarios.Recusado):
        usuarios.validar_senha(senha, 'rafael')


def test_custo_do_hash_em_producao():
    """conftest.py baixa o custo nos outros testes; aqui, um processo limpo confere o valor de verdade."""
    r = subprocess.run([sys.executable, '-c', 'import usuarios; print(usuarios._hash("girassol-azul"))'],
                       capture_output=True, text=True, encoding='utf-8', cwd=usuarios.BASE_DIR)
    assert r.stdout.startswith('scrypt:65536:8:2$'), r.stderr


def test_hash_novo_e_refeito_so_quando_preciso():
    from werkzeug.security import check_password_hash, generate_password_hash
    usuarios.executar('criar', 'ana', 'Ana', 'girassol-azul')
    h = usuarios.todos()['ana']['senha_hash']
    assert h.startswith(usuarios.METODO_HASH + '$') and not usuarios.precisa_refazer_hash(h)
    assert usuarios.precisa_refazer_hash(generate_password_hash('x'))
    lista = usuarios.todos()
    lista['ana']['senha_hash'] = generate_password_hash('curta')  # hash antigo, de custo menor
    usuarios._gravar(lista)
    usuarios.refazer_hash('ana', 'curta')
    novo = usuarios.todos()['ana']['senha_hash']
    assert novo.startswith(usuarios.METODO_HASH + '$') and check_password_hash(novo, 'curta')


def test_agentes_liberar_e_tirar():
    usuarios.executar('criar', 'ana', 'Ana', 'senha-longa-123')
    usuarios.executar('agentes', 'ana', 'financeiro,-vendas')
    u = usuarios.todos()['ana']
    assert u['agentes'] == ['financeiro'] and u['sem_agentes'] == ['vendas']
    with pytest.raises(usuarios.Recusado):
        usuarios.executar('agentes', 'ana', 'vendas,-vendas')
    usuarios.executar('agentes', 'ana', '-')
    u = usuarios.todos()['ana']
    assert u['agentes'] == [] and u['sem_agentes'] == []


def test_login_com_historico_nao_volta_nem_pela_linha_de_comando():
    import registro
    registro.criar_conversa('ana', 'vendas', 'teste')
    with pytest.raises(usuarios.Recusado, match='conversas gravadas'):
        usuarios.executar('criar', 'ana', 'Ana', 'senha-longa-123')


def test_aplicar_grava_tudo_ou_nada():
    usuarios.executar('criar', 'ana', 'Ana', 'senha-longa-123')
    with pytest.raises(usuarios.Recusado):  # única ativa: desativar é recusado e o nome não muda
        usuarios.aplicar('ana', [('alterar', 'Ana Souza'), ('desativar', None)])
    assert usuarios.publicos()[0]['nome'] == 'Ana'


def test_bases_e_base_padrao():
    usuarios.executar('criar', 'ana', 'Ana', 'senha-longa-123')
    with pytest.raises(usuarios.Recusado):
        usuarios.executar('base', 'ana', 'norte')  # não liberada
    usuarios.executar('bases', 'ana', 'norte,sul')
    usuarios.executar('base', 'ana', 'norte')
    u = usuarios.todos()['ana']
    assert u['bases'] == ['NORTE', 'SUL'] and u['base'] == 'NORTE'
    usuarios.executar('bases', 'ana', 'sul')  # tirou a padrão: volta para a primeira
    assert usuarios.todos()['ana']['base'] == ''
    with pytest.raises(usuarios.Recusado):
        usuarios.executar('bases', 'ana', 'nor te!')


def test_acao_desconhecida_nao_remove():
    usuarios.executar('criar', 'ana', 'Ana', 'senha-longa-123')
    usuarios.executar('criar', 'bia', 'Bia', 'senha-longa-456')
    with pytest.raises(usuarios.Recusado):
        usuarios._mudar(usuarios.todos(), 'qualquer', 'ana', None, None)
    assert 'ana' in usuarios.todos()
