import comparar_modelos


def test_relatorio_escapa_html_e_soma():
    r = {'resposta': '<b>x</b>', 'status': 'ok', 'consultas': ['localizar_venda'], 'custo': 0.05, 'segundos': 10}
    saida = comparar_modelos.relatorio(['p<1>'], ['a', 'b'], [{'a': r, 'b': dict(r, custo=0.02)}])
    assert '&lt;b&gt;x&lt;/b&gt;' in saida and 'p&lt;1&gt;' in saida
    assert 'US$ 0.050 no total' in saida and 'US$ 0.020 no total' in saida


def test_ler_perguntas(tmp_path):
    arq = tmp_path / 'p.txt'
    arq.write_text('# comentário\nonde está a venda 10234?\n\nquantas em separação?\n', encoding='utf-8')
    assert comparar_modelos.ler_perguntas(arq) == ['onde está a venda 10234?', 'quantas em separação?']
