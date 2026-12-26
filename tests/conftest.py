import os
import sqlite3
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))


@pytest.fixture(autouse=True)
def ambiente(tmp_path, monkeypatch):
    """Cada teste com banco local, usuários e chave próprios; nada da máquina (.env, comum.env) entra."""
    monkeypatch.setenv('PAINEL_AGENTES_DB', str(tmp_path / 'painel.db'))
    monkeypatch.setenv('PAINEL_AGENTES_USUARIOS', str(tmp_path / 'usuarios.json'))
    monkeypatch.setenv('PAINEL_AGENTES_CONFIG', str(tmp_path / 'config_admin.json'))
    monkeypatch.setenv('SECRET_KEY', 'teste')
    monkeypatch.setenv('CONFIG_COMUM_ENV', str(tmp_path / 'nao-existe.env'))
    monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
    monkeypatch.delenv('AGENTE_MODELO', raising=False)
    monkeypatch.delenv('DB_BASES', raising=False)
    monkeypatch.delenv('DB_BASES_ESTOQUE', raising=False)
    monkeypatch.delenv('DB_SQLITE_PASTA', raising=False)
    monkeypatch.delenv('DB_DATABASE', raising=False)
    # limites fixos: o .env da máquina (que o app lê ao subir) não muda o resultado dos testes
    monkeypatch.setenv('CREDITO_MENSAL_USD', '30')
    monkeypatch.setenv('LIMITE_MENSAL_USUARIO_USD', '4')
    import demo_dados
    monkeypatch.setattr(sqlite3, 'connect', demo_dados.conectar_temporario)
    import usuarios
    monkeypatch.setattr(usuarios, 'METODO_HASH', 'scrypt:1024:8:1')  # o custo real deixaria a suíte lenta
    import registro
    registro.iniciar()
    yield tmp_path


class Bloco:
    def __init__(self, **campos):
        self.__dict__.update(campos)

    def to_dict(self):
        return dict(self.__dict__)


class Uso:
    def __init__(self, entrada=100, gravado=0, lido=900, saida=50):
        self.input_tokens, self.cache_creation_input_tokens = entrada, gravado
        self.cache_read_input_tokens, self.output_tokens = lido, saida


class Resposta:
    def __init__(self, blocos, stop_reason, modelo='claude-opus-5-5'):
        self.content, self.stop_reason, self.model, self.usage = blocos, stop_reason, modelo, Uso()


class ClienteFalso:
    """Imita client.beta.messages.create devolvendo as respostas da fila, e guarda o que recebeu."""

    def __init__(self, respostas):
        self.respostas = list(respostas)
        self.pedidos = []
        self.beta = self
        self.messages = self

    def create(self, **kw):
        self.pedidos.append(kw)
        return self.respostas.pop(0)


def texto(t):
    return Bloco(type='text', text=t)


def ferramenta(nome, entrada, id_='tu_1'):
    return Bloco(type='tool_use', id=id_, name=nome, input=entrada)


@pytest.fixture
def falso():
    return {'ClienteFalso': ClienteFalso, 'Resposta': Resposta, 'texto': texto, 'ferramenta': ferramenta}
