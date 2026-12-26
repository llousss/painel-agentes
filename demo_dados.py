"""Dados fictícios da demonstração e dos testes: três bases SQLite com o esquema de sql/esquema-exemplo.sql.

Clientes, fornecedores, produtos, valores e documentos são inventados. As datas são relativas a hoje, para sempre
haver venda atrasada e cobrança vencida; o sorteio tem semente fixa, então o resto não muda entre execuções.
"""
import random
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from ferramentas_comuns import sem_acento

ESQUEMA = Path(__file__).resolve().parent / 'sql' / 'esquema-exemplo.sql'
BASES = {'MATRIZ': 'demo_matriz', 'NORTE': 'demo_norte', 'SUL': 'demo_sul'}
COM_ESTOQUE = ('MATRIZ', 'NORTE')

CLIENTES = (
    ('Papelaria Aurora', 'Campinas', 'SP'), ('Escola Girassol', 'Sorocaba', 'SP'), ('Livraria Horizonte', 'Curitiba', 'PR'),
    ('Escritório Modelo', 'São Paulo', 'SP'), ('Mercado Boa Praça', 'Londrina', 'PR'), ('Ateliê Primavera', 'Joinville', 'SC'),
    ('Clínica Bem Viver', 'Santos', 'SP'), ('Gráfica Arco-Íris', 'Maringá', 'PR'), ('Hotel Beira-Rio', 'Blumenau', 'SC'),
    ('Cursos Saber Mais', 'Jundiaí', 'SP'),
)
PRODUTOS = (
    ('PAP-0101', 'Papel A4 branco, caixa', 80, 189.90), ('PAP-0102', 'Papel A4 reciclado, caixa', 40, 209.90),
    ('CAN-0201', 'Caneta azul, caixa com 50', 60, 42.50), ('CAN-0202', 'Marcador de quadro, kit', 30, 28.90),
    ('CAD-0301', 'Caderno universitário', 120, 17.90), ('PAS-0401', 'Pasta suspensa, pacote', 50, 64.00),
    ('TON-0501', 'Toner preto compatível', 15, 139.00), ('ETQ-0601', 'Etiqueta adesiva, rolo', 25, 33.40),
)
DESPESAS = (('Energia Exemplo', 'Utilidades', 1850), ('Imobiliária Exemplo', 'Aluguel', 7200),
            ('Papéis Exemplo Ltda', 'Fornecedor', 12480), ('Internet Exemplo', 'Utilidades', 399),
            ('Embalagens Exemplo', 'Fornecedor', 2310), ('Limpeza Exemplo', 'Serviços', 980))


def criar(pasta, hoje=None):
    """Cria os arquivos das três bases em `pasta` e devolve as variáveis de ambiente que apontam para eles."""
    pasta = Path(pasta)
    hoje = hoje or date.today()
    for i, (nome, banco_) in enumerate(BASES.items()):
        conn = sqlite3.connect(pasta / f'{banco_}.db')
        try:
            with conn:
                conn.executescript(ESQUEMA.read_text(encoding='utf-8'))
                _preencher(conn, random.Random(100 + i), hoje, 10_200 + 10_000 * i, nome in COM_ESTOQUE, 60 if i == 0 else 24)
        finally:
            conn.close()
    return {'DB_SQLITE_PASTA': str(pasta), 'DB_BASES': ';'.join(f'{n}={b}' for n, b in BASES.items()),
            'DB_BASES_ESTOQUE': ','.join(COM_ESTOQUE)}


def _preencher(conn, sorteio, hoje, primeiro, com_estoque, quantas):
    dia = lambda n: (hoje + timedelta(days=n)).isoformat()  # noqa: E731
    agora = datetime.now().isoformat(sep=' ', timespec='minutes')
    conn.executemany('INSERT INTO clientes VALUES (?, ?, ?, ?, ?, ?, 1)',
                     [(i, nome, sem_acento(nome), f'{i:08d}000100', cidade, uf)
                      for i, (nome, cidade, uf) in enumerate(CLIENTES, 1)])
    conn.executemany('INSERT INTO produtos VALUES (?, ?, ?, ?, ?)',
                     [(i, sku, desc, sem_acento(desc), minimo) for i, (sku, desc, minimo, _) in enumerate(PRODUTOS, 1)])
    if com_estoque:
        for i, (_, _, minimo, _) in enumerate(PRODUTOS, 1):
            folga = 0.4 if i in (3, 7) else 1.6  # dois produtos sempre abaixo do mínimo
            for deposito, parte in (('Central', 0.65), ('Loja', 0.35)):
                conn.execute('INSERT INTO estoque VALUES (?, ?, ?, ?)', (i, deposito, round(minimo * folga * parte), agora))
    for n in range(quantas):
        criado = -sorteio.randint(0, 45)
        prazo = criado + sorteio.randint(3, 12)
        if prazo < 0:  # prazo vencido: quase tudo já foi entregue
            situacao = sorteio.choices(('ENTREGUE', 'CANCELADO', 'DESPACHADO', 'SEPARACAO'), (82, 6, 8, 4))[0]
        else:
            situacao = sorteio.choices(('ABERTO', 'SEPARACAO', 'DESPACHADO'), (40, 35, 25))[0]
        if n < 3:  # sempre há venda em aberto, em separação e atrasada
            criado, prazo, situacao = ((-1, 5, 'ABERTO'), (-3, 4, 'SEPARACAO'), (-12, -4, 'DESPACHADO'))[n]
        venda, cliente = n + 1, sorteio.randint(1, len(CLIENTES))
        conn.execute('INSERT INTO vendas VALUES (?, ?, ?, ?, ?, ?)',
                     (venda, primeiro + venda, cliente, dia(criado), dia(prazo), situacao))
        total = 0
        for produto in sorted(sorteio.sample(range(1, len(PRODUTOS) + 1), sorteio.randint(1, 3))):
            quantidade, preco = sorteio.randint(2, 20), PRODUTOS[produto - 1][3]
            total += quantidade * preco
            conn.execute('INSERT INTO venda_itens VALUES (?, ?, ?, ?)', (venda, produto, quantidade, preco))
        if situacao == 'CANCELADO':
            continue
        vence = criado + 21
        paga = min(-1, vence + sorteio.randint(-4, 3)) if vence < 3 and n % 6 else None
        conn.execute('INSERT INTO cobrancas VALUES (?, ?, ?, ?, ?, ?, ?)',
                     (venda, f'CB-{primeiro + venda}', cliente, dia(criado), dia(vence), round(total, 2),
                      dia(paga) if paga is not None else None))
    for i, (fornecedor, categoria, valor) in enumerate(DESPESAS):
        for parcela, vence in enumerate((i * 2 - 32, i * 2 - 2, i * 2 + 28)):
            paga = dia(vence) if vence < -1 else None
            conn.execute('INSERT INTO despesas VALUES (?, ?, ?, ?, ?, ?)',
                         (i * 3 + parcela + 1, fornecedor, categoria, dia(vence), valor, paga))


_conectar = sqlite3.connect


def conectar_temporario(*args, **kwargs):
    """sqlite3.connect sem esperar o disco a cada gravação. Só para a demonstração e os testes, cujos arquivos são
    temporários: numa queda de energia o arquivo se perderia."""
    conn = _conectar(*args, **kwargs)
    conn.execute('PRAGMA synchronous = OFF')
    return conn
