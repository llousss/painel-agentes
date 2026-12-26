"""Ferramentas do agente Financeiro (domínio e regras fictícios). Só leem: cada uma usa consultas fixas de banco.py.

Regras do exemplo, de propósito simples: em aberto = sem data de pagamento; vencida = em aberto e com vencimento
antes de hoje. Não há projeção, bloqueio, aprovação nem conciliação.
"""
from datetime import date, timedelta

import banco
from ferramentas_comuns import (CLIENTE, agora, buscar_cliente, cortar, dia_seguinte, esquema, inteiro, limpo, periodo,
                                rodar, somar)

_PERIODO = {'de': {'type': 'string', 'description': 'Primeiro dia, AAAA-MM-DD'},
            'ate': {'type': 'string', 'description': 'Último dia, AAAA-MM-DD'}}

DEFINICOES = [
    {'name': 'cobrancas_em_aberto',
     'description': 'Cobranças ainda não pagas: total a vencer, total vencido e a lista, com os dias de atraso.',
     'input_schema': esquema({'codigo_cliente': {'type': 'integer', 'description': 'Código de buscar_cliente'},
                              'so_vencidas': {'type': 'boolean'}})},
    {'name': 'cobrancas_recebidas',
     'description': 'Cobranças pagas pelos clientes num período, pela data do pagamento.',
     'input_schema': esquema(_PERIODO, ['de', 'ate'])},
    {'name': 'despesas_a_pagar',
     'description': 'Despesas em aberto que vencem nos próximos dias, com as já vencidas, somadas por categoria.',
     'input_schema': esquema({'dias': {'type': 'integer', 'description': 'Quantos dias à frente (padrão 7)'}})},
    {'name': 'vendas_do_periodo',
     'description': 'Valor vendido num período por cliente, sem as vendas canceladas.',
     'input_schema': esquema(_PERIODO, ['de', 'ate'])},
    CLIENTE,
]
NOMES = {d['name'] for d in DEFINICOES}
ROTULOS = {'cobrancas_em_aberto': 'Cobranças em aberto', 'cobrancas_recebidas': 'Cobranças recebidas',
           'despesas_a_pagar': 'Despesas a pagar', 'vendas_do_periodo': 'Vendas do período',
           'buscar_cliente': 'Cadastro de clientes'}


def _cobrancas_em_aberto(entrada):
    entrada = limpo(entrada, {'codigo_cliente', 'so_vencidas'})
    codigo = inteiro(entrada, 'codigo_cliente', 0, 99_999_999, padrao=0)
    hoje = date.today()
    linhas = []
    for l in banco.consultar('cobrancas_em_aberto', [codigo, codigo]):
        atraso = (hoje - date.fromisoformat(l['vence_em'][:10])).days
        linhas.append(l | {'dias_de_atraso': max(0, atraso)})
    vencidas = [l for l in linhas if l['dias_de_atraso']]
    return {'consultado_em': agora(), 'em_aberto': len(linhas), 'valor_em_aberto': somar(linhas),
            'vencidas': len(vencidas), 'valor_vencido': somar(vencidas)} | cortar(
                vencidas if entrada.get('so_vencidas') is True else linhas)


def _cobrancas_recebidas(entrada):
    de, ate = periodo(limpo(entrada, {'de', 'ate'}))
    linhas = banco.consultar('cobrancas_recebidas', [de.isoformat(), dia_seguinte(ate)])
    return {'de': de.isoformat(), 'ate': ate.isoformat(), 'recebidas': len(linhas),
            'valor_recebido': somar(linhas)} | cortar(linhas)


def _despesas_a_pagar(entrada):
    dias = inteiro(limpo(entrada, {'dias'}), 'dias', 0, 90, padrao=7)
    hoje = date.today()
    linhas = [l | {'vencida': l['vence_em'][:10] < hoje.isoformat()}
              for l in banco.consultar('despesas_a_pagar', [dia_seguinte(hoje + timedelta(days=dias))])]
    por_categoria = {}
    for l in linhas:
        por_categoria[l['categoria']] = round(por_categoria.get(l['categoria'], 0) + l['valor'], 2)
    return {'consultado_em': agora(), 'dias': dias, 'despesas': len(linhas), 'valor_total': somar(linhas),
            'valor_vencido': somar([l for l in linhas if l['vencida']]), 'por_categoria': por_categoria} | cortar(linhas)


def _vendas_do_periodo(entrada):
    de, ate = periodo(limpo(entrada, {'de', 'ate'}))
    linhas = [l | {'valor': round(l['valor'], 2)}
              for l in banco.consultar('vendas_do_periodo', [de.isoformat(), dia_seguinte(ate)])]
    return {'de': de.isoformat(), 'ate': ate.isoformat(), 'vendas': sum(l['vendas'] for l in linhas),
            'valor_total': somar(linhas)} | cortar(linhas)


EXECUTORES = {'cobrancas_em_aberto': _cobrancas_em_aberto, 'cobrancas_recebidas': _cobrancas_recebidas,
              'despesas_a_pagar': _despesas_a_pagar, 'vendas_do_periodo': _vendas_do_periodo,
              'buscar_cliente': buscar_cliente}


def executar(nome, entrada):
    return rodar(EXECUTORES, nome, entrada)
