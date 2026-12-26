"""Atalhos da tela vazia (Vendas e Financeiro): cada um aponta para ferramentas que o agente tem, nenhum traz
código ou número fixo, e a tela mostra os grupos com os atalhos de enviar e os de preencher."""
import re

import pytest

import agente
import ferramentas_vendas
import ferramentas_financeiro
from test_app import app_, entrar  # noqa: F401  (fixture e login dos testes do app)

AGENTES = [(agente.AgenteVendas, ferramentas_vendas.NOMES), (agente.AgenteFinanceiro, ferramentas_financeiro.NOMES)]


def _atalhos(classe):
    return [a for _, itens in classe.atalhos for a in itens]


@pytest.mark.parametrize('classe,nomes', AGENTES)
def test_cada_atalho_usa_ferramentas_do_agente(classe, nomes):
    atalhos = _atalhos(classe)
    assert 6 <= len([a for a in atalhos if not a.preencher]) <= 10
    for a in atalhos:
        assert a.ferramentas, a.texto
        assert set(a.ferramentas) <= nomes, a.texto


@pytest.mark.parametrize('classe,nomes', AGENTES)
def test_sem_codigo_ou_numero_fixo_e_os_de_preencher_terminam_em_espaco(classe, nomes):
    for a in _atalhos(classe):
        assert not re.search(r'[A-Z]{3}-?\d', a.texto), a.texto  # nada de código de produto de exemplo
        assert not re.search(r'\d{3,}', a.texto), a.texto                      # nem número de venda de exemplo
        if a.preencher:
            assert a.texto.endswith(' ') and not a.texto.endswith('  ')
        else:
            assert a.texto.endswith('?')


@pytest.mark.parametrize('classe,nomes', AGENTES)
def test_grupo_de_preencher_so_tem_atalhos_de_preencher(classe, nomes):
    for _, itens in classe.atalhos:
        assert len({a.preencher for a in itens}) == 1
    assert classe.dica_completar


@pytest.mark.parametrize('nome,classe,esperado', [
    ('vendas', agente.AgenteVendas, 'data-preencher="Situação da venda "'),
    ('financeiro', agente.AgenteFinanceiro, 'data-preencher="Cobranças em aberto do cliente "'),
])
def test_tela_mostra_grupos_e_atalhos_de_preencher(app_, nome, classe, esperado):  # noqa: F811
    c = app_.app.test_client()
    entrar(c, 'ti', 'senha-do-ti-1234')
    html = c.get(f'/agente/{nome}').get_data(as_text=True)
    for rotulo, _ in classe.atalhos:
        assert f'>{rotulo}</h3>' in html
    assert esperado in html
    assert classe.dica_completar in html
    primeiro = classe.atalhos[0][1][0].texto
    assert f'<button type="button" class="sugestao atalho">{primeiro}</button>' in html
