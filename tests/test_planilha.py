"""Planilha do "Baixar Excel": formatos brasileiros, arquivo válido e a rota que exporta a tabela da resposta."""
import pytest


def test_planilha_converte_formatos_brasileiros():
    import planilha
    assert planilha.converter('R$ 1.234,56') == (1234.56, planilha.REAIS)
    assert planilha.converter('-R$ 10,00') == (-10.0, planilha.REAIS)
    assert planilha.converter('**R$ 5,00**') == (5.0, planilha.REAIS)
    assert planilha.converter('1.234,5') == (1234.5, planilha.DECIMAL)
    assert planilha.converter('12.345') == (12345, planilha.INTEIRO)
    assert planilha.converter('42') == (42, planilha.INTEIRO)
    assert planilha.converter('12,5%') == (0.125, planilha.PORCENTO)
    assert planilha.converter('01/01/1900') == (2.0, planilha.DATA)
    assert planilha.converter('10/12/2026 12:00')[1] == planilha.DATA_HORA
    # códigos ficam texto: SKU, CNPJ, zero à esquerda, número comprido, data inválida
    for codigo in ('PAP-0101', '12.345.678/0001-90', '0123', '35251212345678000190', '31/02/2026'):
        assert planilha.converter(codigo) == (codigo, planilha.TEXTO), codigo


def test_planilha_gera_xlsx_valido():
    import io
    import zipfile
    import xml.dom.minidom
    import planilha
    conteudo = planilha.gerar(['Produto', 'Valor', 'Obs'], [['PAP-0101', 'R$ 1.000,00', 'a < b & "c"\x01'], ['X']],
                              titulo='Vendas: 2ª quinzena / dez')
    with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
        assert set(z.namelist()) >= {'[Content_Types].xml', 'xl/workbook.xml', 'xl/worksheets/sheet1.xml', 'xl/styles.xml'}
        for nome in z.namelist():
            xml.dom.minidom.parseString(z.read(nome))  # todo XML bem formado
        aba = z.read('xl/worksheets/sheet1.xml').decode()
        assert 'a &lt; b &amp; "c"' in aba and '<v>1000.0</v>' in aba and 'A1:C3' in aba
        assert 'Vendas  2ª quinzena   dez' in z.read('xl/workbook.xml').decode()
    with pytest.raises(ValueError):
        planilha.gerar([], [])
    with pytest.raises(ValueError):
        planilha.gerar(['a'], [['x']] * (planilha.MAX_LINHAS + 1))


def test_rota_de_exportar_tabela(ambiente):
    import json as _json
    from werkzeug.security import generate_password_hash
    (ambiente / 'usuarios.json').write_text(_json.dumps({'usuarios': [
        {'login': 'ana', 'nome': 'Ana', 'ativo': True, 'admin': False,
         'senha_hash': generate_password_hash('senha-da-ana-123')}]}), encoding='utf-8')
    import app as modulo
    modulo.app.config['TESTING'] = True
    modulo._falhas.clear()
    c = modulo.app.test_client()
    corpo = {'titulo': 'Produtos em falta', 'cabecalho': ['Produto', 'Falta'], 'linhas': [['PAP-0101', '30']]}
    assert c.post('/api/exportar/tabela', json=corpo).status_code == 401  # sem login
    c.get('/login')
    with c.session_transaction() as s:
        csrf = s['csrf']
    c.post('/login', data={'usuario': 'ana', 'senha': 'senha-da-ana-123', 'csrf': csrf})
    with c.session_transaction() as s:
        csrf = s['csrf']
    assert c.post('/api/exportar/tabela', json=corpo).status_code == 403  # sem CSRF
    r = c.post('/api/exportar/tabela', json=corpo, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 200 and r.data[:2] == b'PK'
    assert r.mimetype.endswith('spreadsheetml.sheet') and 'produtos-em-falta-' in r.headers['Content-Disposition']
    for ruim in ({'cabecalho': 'x', 'linhas': []}, {'cabecalho': ['a'], 'linhas': [[{'x': 1}]]}, {'cabecalho': ['a']}):
        assert c.post('/api/exportar/tabela', json=ruim, headers={'X-CSRF-Token': csrf}).status_code == 400
    grande = {'cabecalho': ['a'], 'linhas': [['x' * 1000]] * 5000}
    assert c.post('/api/exportar/tabela', json=grande, headers={'X-CSRF-Token': csrf}).status_code == 413
    # tabela maior que o limite geral de 32 KB das outras rotas passa aqui
    media = {'cabecalho': ['a'], 'linhas': [['x' * 100]] * 1000}
    assert c.post('/api/exportar/tabela', json=media, headers={'X-CSRF-Token': csrf}).status_code == 200
    assert c.post('/api/perguntar', json={'pergunta': 'x' * 40_000}, headers={'X-CSRF-Token': csrf}).status_code != 202
