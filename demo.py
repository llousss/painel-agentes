"""Modo demonstração: o painel inteiro com dados fictícios, sem SQL Server, sem chave da API, sem rede e sem custo.

    python demo.py            http://127.0.0.1:8000   usuário: visitante   senha: demonstracao

PORT muda a porta e DEMO_SENHA muda a senha. O .env não é lido. O banco do "ERP" (SQLite), o registro do painel e os
usuários ficam numa pasta temporária, apagada ao encerrar. As respostas são de um modelo simulado (demo_modelo.py).
"""
import logging
import os
import random
import secrets
import sqlite3
import tempfile
from datetime import datetime, timedelta

SENHA = 'demonstracao'
# (login, nome, liberações): inventados
PESSOAS = (('visitante', 'Visitante', ('admin',)), ('ana', 'Ana Prado', (('agentes', 'financeiro'), ('bases', 'norte,sul'))),
           ('rafael', 'Rafael Dias', (('bases', 'norte'), ('base', 'norte'))), ('lia', 'Lia Campos', ()))
HISTORICO = (
    ('ana', 'vendas', 'Quais vendas estão atrasadas?'), ('rafael', 'vendas', 'O que está em separação agora?'),
    ('lia', 'vendas', 'Quais produtos estão abaixo do mínimo?'), ('ana', 'financeiro', 'Quanto temos de cobranças vencidas?'),
    ('ana', 'financeiro', 'Quais despesas vencem nos próximos 7 dias?'), ('lia', 'vendas', 'Estoque do produto PAP-0101'),
    ('rafael', 'vendas', 'Estoque do produto CAN-0201'), ('lia', 'vendas', 'Situação da venda 10202'),
    ('ana', 'financeiro', 'Cobranças em aberto do cliente Aurora'), ('rafael', 'vendas', 'Situação da venda 20203'),
    ('ana', 'vendas', 'Quantas vendas temos em cada situação?'), ('lia', 'vendas', 'Estoque do produto TON-0501'),
)
SEM_CONSULTA = (('lia', 'vendas', 'Qual vendedor vendeu mais este mês?'), ('rafael', 'vendas', 'Quanto temos a receber do cliente?'))


def _ambiente(pasta):
    """Tira do processo tudo que apontaria para um sistema real e coloca os caminhos da demonstração."""
    import demo_dados
    sqlite3.connect = demo_dados.conectar_temporario  # tudo aqui é arquivo temporário
    for nome in list(os.environ):
        if nome.startswith(('DB_', 'ANTHROPIC_', 'AGENTE_', 'PAINEL_AGENTES_')) or nome in (
                'CREDITO_MENSAL_USD', 'LIMITE_MENSAL_USUARIO_USD', 'CONFIG_COMUM_ENV'):
            del os.environ[nome]
    os.environ.update(demo_dados.criar(pasta))
    os.environ.update({'PAINEL_AGENTES_DB': os.path.join(pasta, 'painel.db'), 'SECRET_KEY': secrets.token_hex(32),
                       'PAINEL_AGENTES_USUARIOS': os.path.join(pasta, 'usuarios.json'),
                       'PAINEL_AGENTES_CONFIG': os.path.join(pasta, 'config_admin.json')})


def preparar(pasta, historico=True):
    """Monta a demonstração em `pasta` e devolve o app Flask pronto para servir."""
    _ambiente(pasta)
    import configuracao
    configuracao.carregar = lambda *a, **k: []  # nem o .env nem o comum.env entram na demonstração
    import agente
    import app as painel
    import demo_modelo
    import registro
    import usuarios
    registro.iniciar()
    agente._cliente = lambda: demo_modelo.ClienteSimulado(espera=0.5)
    painel.app.jinja_env.globals['demonstracao'] = {'senha': '' if os.environ.get('DEMO_SENHA') else SENHA}
    for login, nome, liberacoes in PESSOAS:
        senha = (os.environ.get('DEMO_SENHA') or SENHA) if login == 'visitante' else secrets.token_urlsafe(16)
        usuarios.executar('criar', login, nome, senha)
        for acao in liberacoes:
            usuarios.executar(*((acao, login) if isinstance(acao, str) else (acao[0], login, acao[1])))
    if historico:
        _historico(agente, registro, demo_modelo)
    return painel.app


def _historico(agente, registro, demo_modelo):
    """Perguntas de demonstração nos últimos dias, rodadas pelo caminho normal, com data e tempo de resposta
    inventados, para as telas de uso, análise e auditoria não ficarem vazias."""
    import bases
    import usuarios
    sorteio = random.Random(7)
    cliente = demo_modelo.ClienteSimulado()
    agora_de_verdade, agora = registro.agora, datetime.now()
    momentos = sorted(agora - timedelta(days=sorteio.randint(0, 40), hours=sorteio.randint(0, 9), minutes=sorteio.randint(1, 59))
                      for _ in range(70))
    momentos = [m.replace(hour=8 + m.hour % 10) if m.date() < agora.date() else m for m in momentos]
    fila = [sorteio.choice(HISTORICO) for _ in momentos[:-len(SEM_CONSULTA)]] + list(SEM_CONSULTA)
    try:
        for momento, (login, nome, pergunta) in zip(sorted(momentos), fila):
            registro.agora = lambda m=momento: m.isoformat(sep=' ', timespec='seconds')
            pessoa = usuarios.todos()[login]
            conversa = registro.criar_conversa(login, nome, pergunta)
            turno = registro.abrir_turno(conversa, login, pergunta)
            fim = agente.responder(agente.AGENTES[nome], conversa, turno, login, pergunta, [], cliente=cliente,
                                   bases_pessoa=bases.da_pessoa(pessoa))
            registro.fechar_turno(turno, conversa, *fim)
            with registro.conexao() as conn:
                conn.execute('UPDATE turnos SET duracao_ms = ? WHERE id = ?', (sorteio.randint(2500, 14000), turno))
                conn.execute('UPDATE ferramentas SET ms = ? WHERE turno_id = ?', (sorteio.randint(60, 1900), turno))
            if pergunta == 'Quais vendas estão atrasadas?':
                atrasadas = turno
    finally:
        registro.agora = agora_de_verdade
    registro.marcar_errada(atrasadas, 'ana', 'Exemplo: faltou dizer quais já saíram para entrega')


def main():
    logging.basicConfig(level=logging.WARNING, format='%(levelname)s %(name)s: %(message)s')
    from waitress import serve
    porta = int(os.environ.get('PORT') or 8000)
    with tempfile.TemporaryDirectory(prefix='painel-demo-', ignore_cleanup_errors=True) as pasta:
        app = preparar(pasta)
        print(f'Demonstração em http://127.0.0.1:{porta}  (usuário: visitante, senha: {os.environ.get("DEMO_SENHA") or SENHA})\n'
              'Dados fictícios e modelo simulado: nada sai desta máquina. Ctrl+C encerra.', flush=True)
        serve(app, host='127.0.0.1', port=porta, threads=8)


if __name__ == '__main__':
    main()
