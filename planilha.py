"""Planilha .xlsx de uma tabela das respostas (botão "Baixar Excel" do chat), sem dependência nova.

O .xlsx é um zip de XML: aqui vai o mínimo que o Excel e o LibreOffice abrem sem reclamar (uma aba, cabeçalho em
negrito e congelado, filtro, largura das colunas). Valores no formato brasileiro viram número ou data de verdade, para
a pessoa somar e filtrar: "R$ 1.234,56", "1.234,56", "12,5%", "1.234", "10/12/2026", "10/12/2026 14:32".
Códigos (SKU, CNPJ, números com zero à esquerda ou com 10 dígitos ou mais) ficam como texto.
"""
import io
import re
import zipfile
from datetime import datetime
from xml.sax.saxutils import escape

MAX_LINHAS = 5000
MAX_COLUNAS = 50
MAX_CELULA = 1000

# estilos (índices de cellXfs abaixo)
TEXTO, CABECALHO, REAIS, DATA, DATA_HORA, INTEIRO, DECIMAL, PORCENTO = range(8)

_REAIS = re.compile(r'^(-?)\s*R\$\s*(-?)\s*([\d.]+(?:,\d+)?)$')
_DECIMAL = re.compile(r'^-?\d{1,3}(?:\.\d{3})*,\d+$|^-?\d+,\d+$')
_MILHAR = re.compile(r'^-?\d{1,3}(?:\.\d{3})+$')
_INTEIRO = re.compile(r'^-?(?:0|[1-9]\d{0,8})$')
_PORCENTO = re.compile(r'^(-?\d+(?:,\d+)?)\s*%$')
_DATA = re.compile(r'^(\d{2})/(\d{2})/(\d{4})(?:\s+(\d{2}):(\d{2}))?$')
_BASE_EXCEL = datetime(1899, 12, 30)


def _numero_br(texto):
    return float(texto.replace('.', '').replace(',', '.'))


def limpar(valor):
    """Texto da célula sem o Markdown (** e `) e sem caracteres de controle, que quebram o XML."""
    texto = re.sub(r'\*\*|`', '', str(valor if valor is not None else ''))
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', texto).strip()[:MAX_CELULA]


def converter(valor):
    """(valor para a célula, estilo): número/data quando o texto é claramente um, senão o texto."""
    texto = limpar(valor)
    if not texto:
        return '', TEXTO
    m = _REAIS.match(texto)
    if m:
        numero = _numero_br(m.group(3))
        return (-numero if '-' in (m.group(1) + m.group(2)) else numero), REAIS
    m = _DATA.match(texto)
    if m:
        dia, mes, ano, hora, minuto = m.groups()
        try:
            quando = datetime(int(ano), int(mes), int(dia), int(hora or 0), int(minuto or 0))
        except ValueError:
            return texto, TEXTO
        serial = (quando - _BASE_EXCEL).total_seconds() / 86400
        return serial, DATA_HORA if hora else DATA
    m = _PORCENTO.match(texto)
    if m:
        return _numero_br(m.group(1)) / 100, PORCENTO
    if _DECIMAL.match(texto):
        return _numero_br(texto), DECIMAL
    if _MILHAR.match(texto):
        return int(texto.replace('.', '')), INTEIRO
    if _INTEIRO.match(texto):
        return int(texto), INTEIRO
    return texto, TEXTO


def _coluna(n):
    letras = ''
    n += 1
    while n:
        n, resto = divmod(n - 1, 26)
        letras = chr(65 + resto) + letras
    return letras


def _celula(ref, valor, estilo):
    if estilo == TEXTO or estilo == CABECALHO:
        if valor == '':
            return f'<c r="{ref}" s="{estilo}"/>'
        return f'<c r="{ref}" s="{estilo}" t="inlineStr"><is><t xml:space="preserve">{escape(valor)}</t></is></c>'
    return f'<c r="{ref}" s="{estilo}"><v>{valor!r}</v></c>'


_ESTILOS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<numFmts count="3"><numFmt numFmtId="164" formatCode="&quot;R$&quot; #,##0.00"/><numFmt numFmtId="165" formatCode="dd/mm/yyyy"/><numFmt numFmtId="166" formatCode="dd/mm/yyyy hh:mm"/></numFmts>
<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>
<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FFE8EEF4"/></patternFill></fill></fills>
<borders count="1"><border/></borders>
<cellStyleXfs count="1"><xf/></cellStyleXfs>
<cellXfs count="8">
<xf numFmtId="0"/>
<xf numFmtId="0" fontId="1" fillId="2" applyFont="1" applyFill="1"/>
<xf numFmtId="164" applyNumberFormat="1"/>
<xf numFmtId="165" applyNumberFormat="1"/>
<xf numFmtId="166" applyNumberFormat="1"/>
<xf numFmtId="3" applyNumberFormat="1"/>
<xf numFmtId="4" applyNumberFormat="1"/>
<xf numFmtId="10" applyNumberFormat="1"/>
</cellXfs>
</styleSheet>"""


def _nome_aba(titulo):
    nome = re.sub(r'[\[\]:*?/\\]', ' ', titulo or '').strip(" '")[:31].strip(" '")
    return nome or 'Tabela'


def gerar(cabecalho, linhas, titulo='Tabela'):
    """Bytes do .xlsx. Levanta ValueError se a tabela passar dos limites."""
    if not cabecalho or len(cabecalho) > MAX_COLUNAS:
        raise ValueError(f'A tabela precisa ter de 1 a {MAX_COLUNAS} colunas.')
    if len(linhas) > MAX_LINHAS:
        raise ValueError(f'A tabela passa de {MAX_LINHAS} linhas.')
    colunas = len(cabecalho)
    larguras = [len(str(c or '')) for c in cabecalho]
    xml_linhas = ['<row r="1">' + ''.join(
        _celula(f'{_coluna(i)}1', limpar(c), CABECALHO)
        for i, c in enumerate(cabecalho)) + '</row>']
    for n, linha in enumerate(linhas, start=2):
        celulas = []
        for i in range(colunas):
            bruto = linha[i] if i < len(linha) else ''
            valor, estilo = converter(bruto)
            larguras[i] = max(larguras[i], min(len(str(bruto or '')), 60))
            celulas.append(_celula(f'{_coluna(i)}{n}', valor, estilo))
        xml_linhas.append(f'<row r="{n}">' + ''.join(celulas) + '</row>')
    ultima = f'{_coluna(colunas - 1)}{max(len(linhas) + 1, 1)}'
    cols = ''.join(f'<col min="{i + 1}" max="{i + 1}" width="{min(max(w, 6), 60) + 2}" customWidth="1"/>'
                   for i, w in enumerate(larguras))
    aba = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
           '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
           '</sheetView></sheetViews>'
           f'<cols>{cols}</cols><sheetData>{"".join(xml_linhas)}</sheetData>'
           f'<autoFilter ref="A1:{ultima}"/></worksheet>')
    nome_aba = escape(_nome_aba(titulo), {'"': '&quot;'})
    arquivos = {
        '[Content_Types].xml': (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '</Types>'),
        '_rels/.rels': (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'),
        'xl/workbook.xml': (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name="{nome_aba}" sheetId="1" r:id="rId1"/></sheets>'
            '<definedNames><definedName name="_xlnm._FilterDatabase" localSheetId="0" hidden="1">'
            f"'{nome_aba.replace(chr(39), chr(39) * 2)}'!$A$1:${_coluna(colunas - 1)}${max(len(linhas) + 1, 1)}"
            '</definedName></definedNames></workbook>'),
        'xl/_rels/workbook.xml.rels': (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '</Relationships>'),
        'xl/styles.xml': _ESTILOS,
        'xl/worksheets/sheet1.xml': aba,
    }
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, 'w', zipfile.ZIP_DEFLATED) as z:
        for nome, conteudo in arquivos.items():
            z.writestr(nome, conteudo)
    return saida.getvalue()
