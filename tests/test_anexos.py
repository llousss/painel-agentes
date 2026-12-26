"""Anexos do botão "Resposta errada": envio, limites, quem pode abrir, tirar e desfazer."""
import io
import json

import pytest
from werkzeug.security import generate_password_hash

from test_app import app_, entrar, esperar  # noqa: F401  (fixture app_)

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 40
PDF = b'%PDF-1.4\n%fim'


@pytest.fixture
def turno(app_, monkeypatch):
    """Ana fez uma pergunta respondida; devolve (cliente da Ana, cabeçalhos, turno_id, cliente do TI, cabeçalhos TI)."""
    monkeypatch.setattr(app_.agente, 'responder', lambda *a, **k: (
        'ok', 'São 38 vendas', [], [{'role': 'user', 'content': [{'type': 'text', 'text': 'x'}]},
                                       {'role': 'assistant', 'content': [{'type': 'text', 'text': 'r'}]}]))
    c = app_.app.test_client()
    _, csrf = entrar(c, 'ana', 'senha-da-ana-123')
    h = {'X-CSRF-Token': csrf}
    r = c.post('/api/perguntar', json={'pergunta': 'quantas em separação?'}, headers=h).get_json()
    esperar(c, r['turno_id'], csrf)
    ti = app_.app.test_client()
    _, csrf_ti = entrar(ti, 'ti', 'senha-do-ti-1234')
    return c, h, r['turno_id'], ti, {'X-CSRF-Token': csrf_ti}


def _enviar(c, h, turno_id, arquivos, comentario='o certo é 31'):
    dados = {'errada': 'true', 'comentario': comentario,
             'anexos': [(io.BytesIO(conteudo), nome) for nome, conteudo in arquivos]}
    return c.post(f'/api/turnos/{turno_id}/avaliacao', data=dados, headers=h, content_type='multipart/form-data')


def test_marca_com_anexos_e_admin_ve(app_, turno, ambiente):
    c, h, turno_id, ti, _ = turno
    r = _enviar(c, h, turno_id, [('relatório.pdf', PDF), ('print.png', PNG)])
    assert r.status_code == 200, r.get_json()
    corpo = r.get_json()
    assert corpo['errada'] is True and corpo['comentario_erro'] == 'o certo é 31'
    assert [a['nome'] for a in corpo['anexos']] == ['relatório.pdf', 'print.png']
    assert corpo['anexos'][0]['tamanho'] == len(PDF)
    # no disco, com nome sorteado, dentro de dados/anexos/<turno>/
    gravados = list((ambiente / 'anexos' / str(turno_id)).iterdir())
    assert len(gravados) == 2 and all('relat' not in g.name for g in gravados)

    # o chat traz os anexos com o turno
    assert [a['nome'] for a in c.get(f'/api/turnos/{turno_id}').get_json()['anexos']] == ['relatório.pdf', 'print.png']
    # PDF abre no navegador; o conteúdo é o enviado
    pdf_id = corpo['anexos'][0]['id']
    aberto = c.get(f'/api/anexos/{pdf_id}')
    assert aberto.status_code == 200 and aberto.data == PDF and aberto.mimetype == 'application/pdf'
    assert aberto.headers['Content-Disposition'].startswith('inline')
    assert aberto.headers['X-Content-Type-Options'] == 'nosniff'

    # admin: na lista de erradas, no turno completo e consegue abrir
    errada = ti.get('/api/uso').get_json()['erradas'][0]
    assert [a['nome'] for a in errada['anexos']] == ['relatório.pdf', 'print.png']
    assert len(ti.get(f'/api/uso/turno/{turno_id}').get_json()['turno']['avaliacao']['anexos']) == 2
    assert ti.get(f'/api/anexos/{pdf_id}').status_code == 200


def test_planilha_baixa_e_outra_pessoa_nao_abre(app_, turno, ambiente):
    c, h, turno_id, _, _ = turno
    corpo = _enviar(c, h, turno_id, [('fechamento.xlsx', b'PK\x03\x04resto')]).get_json()
    baixado = c.get(f"/api/anexos/{corpo['anexos'][0]['id']}")
    assert baixado.headers['Content-Disposition'].startswith('attachment')
    # outra pessoa (não admin) não abre nem tira
    usuarios = ambiente / 'usuarios.json'
    dados = json.loads(usuarios.read_text(encoding='utf-8'))
    dados['usuarios'].append({'login': 'bia', 'nome': 'Bia', 'ativo': True, 'admin': False,
                              'senha_hash': generate_password_hash('senha-da-bia-123')})
    usuarios.write_text(json.dumps(dados), encoding='utf-8')
    b = app_.app.test_client()
    _, csrf_b = entrar(b, 'bia', 'senha-da-bia-123')
    anexo_id = corpo['anexos'][0]['id']
    assert b.get(f'/api/anexos/{anexo_id}').status_code == 404
    assert b.post(f'/api/anexos/{anexo_id}/remover', headers={'X-CSRF-Token': csrf_b}).status_code == 404


@pytest.mark.parametrize('nome, conteudo, trecho', [
    ('virus.exe', b'MZ', 'tipo não aceito'),
    ('falso.pdf', b'<html>', 'não é um arquivo PDF'),
    ('falso.png', b'GIF89a', 'não é um arquivo PNG'),
    ('vazio.csv', b'', 'está vazio'),
    ('binario.txt', b'abc\x00def', 'não é um arquivo de texto'),
])
def test_recusa_tipo_e_conteudo_e_nao_marca(app_, turno, ambiente, nome, conteudo, trecho):
    c, h, turno_id, _, _ = turno
    r = _enviar(c, h, turno_id, [('ok.png', PNG), (nome, conteudo)])
    assert r.status_code == 400 and trecho in r.get_json()['erro']
    # nada gravado e a resposta não ficou marcada
    assert not (ambiente / 'anexos' / str(turno_id)).exists()
    assert c.get(f'/api/turnos/{turno_id}').get_json()['errada'] is False


def test_limite_de_quantidade(app_, turno):
    c, h, turno_id, _, _ = turno
    assert _enviar(c, h, turno_id, [(f'p{i}.png', PNG) for i in range(4)]).status_code == 200
    r = _enviar(c, h, turno_id, [('a.png', PNG), ('b.png', PNG)])
    assert r.status_code == 400 and 'já tem 4' in r.get_json()['erro']
    assert _enviar(c, h, turno_id, [('e.png', PNG)]).status_code == 200  # o 5º ainda entra
    assert len(c.get(f'/api/turnos/{turno_id}').get_json()['anexos']) == 5


def test_arquivo_grande_demais(app_, turno, monkeypatch):
    c, h, turno_id, _, _ = turno
    monkeypatch.setattr(app_.anexos, 'LIMITE_ARQUIVO', 20)
    r = _enviar(c, h, turno_id, [('grande.pdf', PDF + b'x' * 30)])
    assert r.status_code in (400, 413)
    assert c.get(f'/api/turnos/{turno_id}').get_json()['errada'] is False


def test_tirar_anexo_e_desfazer_apaga_do_disco(app_, turno, ambiente):
    c, h, turno_id, ti, h_ti = turno
    corpo = _enviar(c, h, turno_id, [('a.png', PNG), ('b.pdf', PDF)]).get_json()
    pasta = ambiente / 'anexos' / str(turno_id)
    # admin não tira anexo dos outros
    assert ti.post(f"/api/anexos/{corpo['anexos'][0]['id']}/remover", headers=h_ti).status_code == 404
    r = c.post(f"/api/anexos/{corpo['anexos'][0]['id']}/remover", headers=h).get_json()
    assert [a['nome'] for a in r['anexos']] == ['b.pdf'] and len(list(pasta.iterdir())) == 1
    assert c.get(f"/api/anexos/{corpo['anexos'][0]['id']}").status_code == 404
    # desfazer a marca leva os anexos junto (banco e disco)
    assert c.post(f'/api/turnos/{turno_id}/avaliacao', json={'errada': False}, headers=h).get_json() == \
        {'errada': False, 'anexos': []}
    assert not pasta.exists()
    assert c.get(f"/api/anexos/{corpo['anexos'][1]['id']}").status_code == 404


def test_anexo_novo_volta_para_conferir(app_, turno):
    import registro
    c, h, turno_id, _, _ = turno
    _enviar(c, h, turno_id, [])
    registro.conferir_errada(turno_id, True)
    assert registro.turno_completo(turno_id)['avaliacao']['conferida_em']
    _enviar(c, h, turno_id, [('mais.png', PNG)])
    assert registro.turno_completo(turno_id)['avaliacao']['conferida_em'] is None


def test_nome_limpo():
    import anexos
    assert anexos.nome_limpo('C:\\fakepath\\..\\rel<1>.pdf') == 'rel 1.pdf'
    assert anexos.nome_limpo('../../etc/passwd') == 'passwd'
    assert anexos.nome_limpo('') == 'anexo'
    assert len(anexos.nome_limpo('a' * 300 + '.xlsx')) == 120


def _xlsx(partes):
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        for nome, texto in partes.items():
            z.writestr(nome, texto)
    return buf.getvalue()


_NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" ' \
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
_RELS = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
         '<Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/>'
         '<Relationship Id="rId2" Target="/xl/worksheets/sheet2.xml" Type="x"/></Relationships>')


def test_previa_xlsx_le_abas_textos_datas_e_formulas():
    import previa_planilha as pp
    conteudo = _xlsx({
        'xl/workbook.xml': f'<workbook {_NS}><sheets><sheet name="Vendas" r:id="rId1"/><sheet name="Resumo" r:id="rId2"/>'
                           '</sheets></workbook>',
        'xl/_rels/workbook.xml.rels': _RELS,
        'xl/sharedStrings.xml': f'<sst {_NS}><si><t>Produto</t></si><si><r><t>Total </t></r><r><t>R$</t></r></si></sst>',
        'xl/styles.xml': f'<styleSheet {_NS}><numFmts><numFmt numFmtId="164" formatCode="dd/mm/yyyy hh:mm"/></numFmts>'
                         '<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/><xf numFmtId="10"/></cellXfs>'
                         '</styleSheet>',
        'xl/worksheets/sheet1.xml': f'<worksheet {_NS}><sheetData>'
            '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="s"><v>1</v></c></row>'
            '<row r="3"><c r="A3" t="inlineStr"><is><t>PAP0101</t></is></c><c r="B3" s="1"><v>46366</v></c>'
            '<c r="C3"><f>SUM(X1)</f><v>1234.5</v></c><c r="D3" s="2"><v>46366.6</v></c><c r="E3" s="3"><v>0.125</v></c>'
            '<c r="F3" t="b"><v>1</v></c><c r="G3"><v>12345678000199</v></c></row></sheetData></worksheet>',
        'xl/worksheets/sheet2.xml': f'<worksheet {_NS}><sheetData/></worksheet>',
    })
    abas = pp.gerar('relatorio.xlsx', conteudo)['abas']
    assert [a['nome'] for a in abas] == ['Vendas', 'Resumo']
    assert abas[0]['linhas'] == [
        ['Produto', '', 'Total R$', '', '', '', ''],
        ['', '', '', '', '', '', ''],
        ['PAP0101', '10/12/2026', '1234,5', '10/12/2026 14:24', '12,50%', 'VERDADEIRO', '12345678000199'],
    ]
    assert abas[1]['linhas'] == [] and not abas[0]['mais_linhas']


def test_previa_corta_linhas_e_colunas(monkeypatch):
    import previa_planilha as pp
    monkeypatch.setattr(pp, 'MAX_LINHAS', 3)
    monkeypatch.setattr(pp, 'MAX_COLUNAS', 2)
    aba = pp.gerar('a.csv', 'a,b,c\n1,2,3\n4,5,6\n7,8,9\n'.encode())['abas'][0]
    assert aba['linhas'] == [['a', 'b'], ['1', '2'], ['4', '5']] and aba['mais_linhas'] and aba['mais_colunas']
    # CSV do Excel brasileiro: ";" e acentos em cp1252
    assert pp.gerar('b.csv', 'Cidade;Valor\nSão Paulo;1,5\n'.encode('cp1252'))['abas'][0]['linhas'][1] == ['São Paulo', '1,5']


@pytest.mark.parametrize('nome, conteudo, trecho', [
    ('velho.xls', b'\xd0\xcf\x11\xe0', 'só para .xlsx e .csv'),
    ('quebrado.xlsx', b'PK\x03\x04lixo', 'não é um .xlsx válido'),
    ('doc.xlsx', None, 'não é uma planilha'),
])
def test_previa_recusa(nome, conteudo, trecho):
    import previa_planilha as pp
    if conteudo is None:
        conteudo = _xlsx({'word/document.xml': '<x/>'})
    with pytest.raises(pp.SemPrevia, match=trecho):
        pp.gerar(nome, conteudo)


def test_previa_recusa_doctype_e_parte_gigante(monkeypatch):
    import previa_planilha as pp
    bomba = _xlsx({'xl/workbook.xml': '<!DOCTYPE x [<!ENTITY a "aaaa">]><workbook/>'})
    with pytest.raises(pp.SemPrevia, match='estranho'):
        pp.gerar('a.xlsx', bomba)
    monkeypatch.setattr(pp, 'LIMITE_PARTE', 10)
    with pytest.raises(pp.SemPrevia, match='grande demais'):
        pp.gerar('a.xlsx', _xlsx({'xl/workbook.xml': f'<workbook {_NS}/>'}))


def test_rota_previa(app_, turno):
    import planilha
    c, h, turno_id, ti, _ = turno
    xlsx = planilha.gerar(['Produto', 'Valor'], [['PAP0101', '1.234,56']], 'Vendas')
    corpo = _enviar(c, h, turno_id, [('vendas.xlsx', xlsx), ('print.png', PNG)]).get_json()
    planilha_id, png_id = corpo['anexos'][0]['id'], corpo['anexos'][1]['id']
    r = c.get(f'/api/anexos/{planilha_id}/previa').get_json()
    assert r['nome'] == 'vendas.xlsx' and r['abas'][0]['linhas'] == [['Produto', 'Valor'], ['PAP0101', '1.234,56']]
    assert ti.get(f'/api/anexos/{planilha_id}/previa').status_code == 200  # admin vê
    assert c.get(f'/api/anexos/{png_id}/previa').status_code == 422
    assert c.get('/api/anexos/9999/previa').status_code == 404
