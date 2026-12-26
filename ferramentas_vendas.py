"""Ferramentas do agente Vendas e Estoque (domínio fictício). Só leem: cada uma usa consultas fixas de banco.py."""
from datetime import date

import banco
from ferramentas_comuns import (CLIENTE, EntradaInvalida, buscar_cliente, como_like, cortar, esquema, inteiro, limpo,
                                rodar, sem_acento, somar, texto)

SITUACOES = ('ABERTO', 'SEPARACAO', 'DESPACHADO')

DEFINICOES = [
    {'name': 'localizar_venda',
     'description': 'Uma venda pelo número: cliente, situação, data prometida, itens e valor.',
     'input_schema': esquema({'numero': {'type': 'integer', 'description': 'Número da venda'}}, ['numero'])},
    {'name': 'vendas_por_situacao',
     'description': 'Quantidade e valor das vendas em andamento em cada situação. Com "situacao" ou "cliente", '
                    'filtra e lista as vendas.',
     'input_schema': esquema({'situacao': {'type': 'string', 'enum': list(SITUACOES)},
                              'cliente': {'type': 'string', 'description': 'Parte do nome do cliente'}})},
    {'name': 'vendas_atrasadas',
     'description': 'Vendas em andamento com a data prometida vencida, das mais atrasadas para as menos.',
     'input_schema': esquema({'dias_minimos': {'type': 'integer', 'description': 'Atraso mínimo em dias (padrão 1)'}})},
    {'name': 'estoque_do_produto',
     'description': 'Quantidade em cada depósito de um produto, pelo código (SKU) ou por parte da descrição.',
     'input_schema': esquema({'produto': {'type': 'string', 'description': 'SKU ou parte da descrição'}}, ['produto'])},
    {'name': 'produtos_abaixo_do_minimo',
     'description': 'Produtos cuja soma dos depósitos está abaixo do estoque mínimo do cadastro.',
     'input_schema': esquema()},
    CLIENTE,
]
NOMES = {d['name'] for d in DEFINICOES}
ROTULOS = {'localizar_venda': 'Venda', 'vendas_por_situacao': 'Vendas por situação',
           'vendas_atrasadas': 'Vendas atrasadas', 'estoque_do_produto': 'Estoque do produto',
           'produtos_abaixo_do_minimo': 'Abaixo do mínimo', 'buscar_cliente': 'Cadastro de clientes'}
PRECISA_ESTOQUE = frozenset({'estoque_do_produto', 'produtos_abaixo_do_minimo'})


def _localizar_venda(entrada):
    numero = inteiro(limpo(entrada, {'numero'}), 'numero', 1, 99_999_999)
    achadas = banco.consultar('venda', [numero])
    if not achadas:
        return {'encontrada': False, 'numero': numero}
    itens = banco.consultar('itens_da_venda', [numero])
    for i in itens:
        i['total'] = round(i['quantidade'] * i['preco_unitario'], 2)
    return {'encontrada': True} | achadas[0] | {'valor': somar(itens, 'total'), 'itens': itens}


def _vendas_por_situacao(entrada):
    entrada = limpo(entrada, {'situacao', 'cliente'})
    linhas, lida_em = banco.vendas_em_andamento()
    situacao = entrada.get('situacao')
    if situacao is not None and situacao not in SITUACOES:
        raise EntradaInvalida(f'"situacao" precisa ser uma de: {", ".join(SITUACOES)}.')
    if situacao:
        linhas = [l for l in linhas if l['situacao'] == situacao]
    if entrada.get('cliente'):
        cliente = sem_acento(texto(entrada, 'cliente'))
        linhas = [l for l in linhas if cliente in sem_acento(l['cliente'])]
    grupos = [{'situacao': s, 'vendas': sum(l['situacao'] == s for l in linhas),
               'valor': somar([l for l in linhas if l['situacao'] == s])} for s in SITUACOES if not situacao or s == situacao]
    saida = {'lida_em': lida_em, 'total': len(linhas), 'valor_total': somar(linhas), 'situacoes': grupos}
    return saida | (cortar(linhas) if situacao or entrada.get('cliente') else {})


def _vendas_atrasadas(entrada):
    minimo = inteiro(limpo(entrada, {'dias_minimos'}), 'dias_minimos', 1, 365, padrao=1)
    linhas, lida_em = banco.vendas_em_andamento()
    hoje = date.today()
    atrasadas = [l | {'dias_de_atraso': (hoje - date.fromisoformat(l['prometido_para'][:10])).days} for l in linhas]
    atrasadas = sorted((l for l in atrasadas if l['dias_de_atraso'] >= minimo), key=lambda l: -l['dias_de_atraso'])
    return {'lida_em': lida_em, 'atrasadas': len(atrasadas), 'valor_total': somar(atrasadas)} | cortar(atrasadas)


def _estoque_do_produto(entrada):
    produto = texto(limpo(entrada, {'produto'}), 'produto')
    produtos = {}
    for l in banco.consultar('estoque', [produto.upper(), como_like(produto)]):
        p = produtos.setdefault(l['sku'], {'sku': l['sku'], 'descricao': l['descricao'], 'total': 0,
                                           'estoque_minimo': l['estoque_minimo'], 'depositos': []})
        p['total'] += l['quantidade']
        p['depositos'].append({k: l[k] for k in ('deposito', 'quantidade', 'atualizado_em')})
    return {'encontrados': len(produtos)} | cortar(list(produtos.values()))


def _produtos_abaixo_do_minimo(entrada):
    limpo(entrada, set())
    linhas = [l | {'falta': l['estoque_minimo'] - l['quantidade']} for l in banco.consultar('abaixo_do_minimo')]
    return {'produtos': len(linhas)} | cortar(sorted(linhas, key=lambda l: -l['falta']))


EXECUTORES = {'localizar_venda': _localizar_venda, 'vendas_por_situacao': _vendas_por_situacao,
              'vendas_atrasadas': _vendas_atrasadas, 'estoque_do_produto': _estoque_do_produto,
              'produtos_abaixo_do_minimo': _produtos_abaixo_do_minimo, 'buscar_cliente': buscar_cliente}


def executar(nome, entrada):
    return rodar(EXECUTORES, nome, entrada)
