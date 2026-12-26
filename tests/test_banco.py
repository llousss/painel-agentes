"""Garantias de leitura de banco.py: toda consulta é SELECT fixo, com parâmetros, e a conexão não escreve."""
import re
import sqlite3

import pytest

import banco
import demo_dados

PROIBIDO = re.compile(r'\b(insert|update|delete|merge|drop|alter|create|truncate|exec|execute|into|grant|pragma|attach)\b', re.I)


@pytest.fixture
def bases_demo(tmp_path, monkeypatch):
    for nome, valor in demo_dados.criar(tmp_path).items():
        monkeypatch.setenv(nome, valor)
    banco.limpar_cache()
    yield tmp_path
    banco.limpar_cache()


@pytest.mark.parametrize('nome', sorted(banco.CONSULTAS))
def test_consulta_so_le(nome):
    sql = banco.CONSULTAS[nome]
    assert sql.strip().upper().startswith('SELECT ') and ';' not in sql and '--' not in sql
    assert not PROIBIDO.search(sql)


def test_todo_sql_do_modulo_esta_registrado():
    assert {v for k, v in vars(banco).items() if k.startswith('_SQL_')} == set(banco.CONSULTAS.values())


@pytest.mark.parametrize('nome', sorted(banco.CONSULTAS))
def test_consulta_roda_no_esquema_de_exemplo(bases_demo, nome):
    sql = banco.CONSULTAS[nome]
    assert isinstance(banco.consultar(nome, ['2026-01-01'] * sql.count('?')), list)


def test_conexao_recusa_escrita(bases_demo):
    conn = banco._abrir(5)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("UPDATE clientes SET nome = 'x'")
    finally:
        conn.close()


def test_limite_de_linhas(bases_demo, monkeypatch):
    monkeypatch.setattr(banco, 'MAX_LINHAS', 3)
    assert len(banco.consultar('vendas_em_andamento')) == 3


def test_erro_do_banco_nao_mostra_detalhe(bases_demo, monkeypatch):
    monkeypatch.setitem(banco.CONSULTAS, 'venda', 'SELECT segredo FROM tabela_que_nao_existe')
    with pytest.raises(banco.ErroBanco) as erro:
        banco.consultar('venda')
    assert str(erro.value) == 'Essa informação não existe na base Matriz.'
    monkeypatch.setenv('DB_SQLITE_PASTA', str(bases_demo / 'nao-existe'))
    with pytest.raises(banco.ErroBanco) as erro:
        banco.consultar('clientes', ['%a%', '-'])
    assert 'nao-existe' not in str(erro.value) and 'conectar' in str(erro.value)
