"""Prévia de planilha anexada (.xlsx e .csv) para ver no navegador sem baixar, sem dependência nova.

O .xlsx é um zip de XML: lê as abas, os textos compartilhados e os formatos de data, só até o limite de linhas e
colunas da prévia. Valores saem como texto no formato brasileiro (1.234,56; 10/12/2026). Fórmulas mostram o último
valor calculado que o Excel gravou. O .xls antigo (binário) não tem prévia: baixa.

Proteções: parte do zip descompactada acima de LIMITE_PARTE é recusada (zip-bomba), XML com DOCTYPE é recusado e
a leitura de cada aba para assim que passa das linhas da prévia."""
import csv
import io
import posixpath
import re
import zipfile
from datetime import datetime, timedelta
from xml.etree import ElementTree as ET

MAX_LINHAS = 200
MAX_COLUNAS = 40
MAX_ABAS = 15
MAX_CELULA = 300
LIMITE_PARTE = 60 * 1024 * 1024   # XML descompactado de uma parte (aba, textos)

_NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
_REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'
_PKG = '{http://schemas.openxmlformats.org/package/2006/relationships}'
_DATAS_PADRAO = set(range(14, 23)) | {45, 46, 47}
_BASE_EXCEL = datetime(1899, 12, 30)
_REF = re.compile(r'([A-Z]+)(\d+)')


class SemPrevia(Exception):
    """Arquivo sem prévia possível: a mensagem vai para a pessoa (ela ainda pode baixar)."""


def tem_previa(nome):
    return nome.lower().endswith(('.xlsx', '.csv'))


def gerar(nome, conteudo):
    """{'abas': [{'nome', 'linhas': [[str]], 'mais_linhas', 'mais_colunas'}]} do arquivo. Levanta SemPrevia."""
    if nome.lower().endswith('.csv'):
        return {'abas': [_csv(conteudo)]}
    if nome.lower().endswith('.xlsx'):
        return {'abas': _xlsx(conteudo)}
    raise SemPrevia('Prévia só para .xlsx e .csv. Baixe o arquivo para abrir no Excel.')


# --- CSV ---
def _csv(conteudo):
    for codificacao in ('utf-8-sig', 'cp1252'):
        try:
            texto = conteudo.decode(codificacao)
            break
        except UnicodeDecodeError:
            continue
    primeira = texto.split('\n', 1)[0]
    separador = max(';,\t|', key=primeira.count)
    linhas, mais_linhas, mais_colunas = [], False, False
    for linha in csv.reader(io.StringIO(texto), delimiter=separador):
        if len(linhas) >= MAX_LINHAS:
            mais_linhas = True
            break
        mais_colunas = mais_colunas or len(linha) > MAX_COLUNAS
        linhas.append([c[:MAX_CELULA] for c in linha[:MAX_COLUNAS]])
    return {'nome': 'CSV', 'linhas': _aparar(linhas), 'mais_linhas': mais_linhas, 'mais_colunas': mais_colunas}


# --- XLSX ---
def _abrir_parte(zf, caminho):
    try:
        info = zf.getinfo(caminho)
    except KeyError:
        return None
    if info.file_size > LIMITE_PARTE:
        raise SemPrevia('A planilha é grande demais para a prévia. Baixe o arquivo para abrir no Excel.')
    parte = zf.open(info)
    if b'<!DOCTYPE' in parte.read(4096).upper():
        raise SemPrevia('Planilha com conteúdo estranho: sem prévia.')
    return zf.open(info)


def _xml(zf, caminho):
    parte = _abrir_parte(zf, caminho)
    if parte is None:
        return None
    with parte:
        return ET.parse(parte).getroot()


def _xlsx(conteudo):
    try:
        zf = zipfile.ZipFile(io.BytesIO(conteudo))
    except zipfile.BadZipFile as erro:
        raise SemPrevia('Esse arquivo não é um .xlsx válido.') from erro
    try:
        with zf:
            livro = _xml(zf, 'xl/workbook.xml')
            if livro is None:
                raise SemPrevia('Esse arquivo não é uma planilha do Excel.')
            rels = _xml(zf, 'xl/_rels/workbook.xml.rels')
            alvos = {r.get('Id'): r.get('Target') for r in (rels if rels is not None else [])
                     if r.tag == f'{_PKG}Relationship'}
            textos = _textos(zf)
            formatos = _estilos_data(zf)
            abas = []
            for aba in livro.iter(f'{_NS}sheet'):
                if len(abas) >= MAX_ABAS:
                    break
                alvo = alvos.get(aba.get(_REL))
                if not alvo:
                    continue
                caminho = alvo.lstrip('/') if alvo.startswith('/') else posixpath.normpath(posixpath.join('xl', alvo))
                abas.append({'nome': aba.get('name') or f'Aba {len(abas) + 1}'} | _aba(zf, caminho, textos, formatos))
    except ET.ParseError as erro:
        raise SemPrevia('Não consegui ler essa planilha. Baixe o arquivo para abrir no Excel.') from erro
    if not abas:
        raise SemPrevia('A planilha não tem abas para mostrar.')
    return abas


def _texto_de(no):
    """Texto de um <si>/<is>: junta os <t>, inclusive dos trechos formatados (<r>), sem a fonética (<rPh>)."""
    partes = []
    for filho in no:
        if filho.tag == f'{_NS}t':
            partes.append(filho.text or '')
        elif filho.tag == f'{_NS}r':
            partes.extend(t.text or '' for t in filho.iter(f'{_NS}t'))
    return ''.join(partes)


def _textos(zf):
    raiz = _xml(zf, 'xl/sharedStrings.xml')
    return [] if raiz is None else [_texto_de(si) for si in raiz.iter(f'{_NS}si')]


# formatos numéricos padrão do Excel: id -> (casas, milhar, porcentagem)
_NUMEROS_PADRAO = {1: (0, False, False), 2: (2, False, False), 3: (0, True, False), 4: (2, True, False),
                   9: (0, False, True), 10: (2, False, True), 37: (0, True, False), 38: (0, True, False),
                   39: (2, True, False), 40: (2, True, False), 41: (0, True, False), 42: (0, True, False),
                   43: (2, True, False), 44: (2, True, False)}


def _formato_numero(codigo_original):
    """('num', casas, milhar, porcentagem, prefixo) de um código como "R$ #,##0.00" ou "0.0%"."""
    secao = codigo_original.split(';', 1)[0]
    prefixo = 'R$ ' if 'R$' in secao else ''
    limpo = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.|_.|\*.', '', secao)
    casas = re.search(r'[0#]\.([0#]+)', limpo)
    return ('num', len(casas.group(1)) if casas else 0, bool(re.search(r'[0#],[0#]', limpo)), '%' in limpo, prefixo)


def _estilos_data(zf):
    """Formato de cada índice de estilo (atributo s da célula): 'data', 'data_hora' ou ('num', casas, milhar,
    porcentagem, prefixo). Estilo sem formato (Geral) não entra."""
    raiz = _xml(zf, 'xl/styles.xml')
    if raiz is None:
        return {}
    proprios = {}
    for fmt in raiz.iter(f'{_NS}numFmt'):
        original = fmt.get('formatCode') or ''
        codigo = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', '', original).lower()
        num_id = int(fmt.get('numFmtId') or -1)
        if re.search(r'[dy]', codigo) or (re.search(r'[hs]', codigo) and 'm' in codigo):
            proprios[num_id] = 'data_hora' if re.search(r'[hs]', codigo) else 'data'
        elif re.search(r'[0#]', codigo):
            proprios[num_id] = _formato_numero(original)
    xfs = raiz.find(f'{_NS}cellXfs')
    formatos = {}
    for i, xf in enumerate(xfs if xfs is not None else []):
        num = int(xf.get('numFmtId') or 0)
        if num in proprios:
            formatos[i] = proprios[num]
        elif num in _DATAS_PADRAO:
            formatos[i] = 'data' if num in (14, 15, 16, 17) else 'data_hora'
        elif num in _NUMEROS_PADRAO:
            formatos[i] = ('num', *_NUMEROS_PADRAO[num], '')
    return formatos


def _coluna(letras):
    n = 0
    for letra in letras:
        n = n * 26 + ord(letra) - 64
    return n - 1


def _numero(valor, estilo, formatos):
    try:
        x = float(valor)
    except ValueError:
        return valor
    formato = formatos.get(estilo)
    if isinstance(formato, tuple):
        _, casas, milhar, porcentagem, prefixo = formato
        if porcentagem:
            x *= 100
        texto = f'{abs(x):{"," if milhar else ""}.{casas}f}'.replace(',', '_').replace('.', ',').replace('_', '.')
        return ('-' if x < 0 and float(texto.replace('.', '').replace(',', '.')) else '') + prefixo + texto \
            + ('%' if porcentagem else '')
    if formato and 0 <= x < 2958466:
        d = _BASE_EXCEL + timedelta(days=x)
        if formato == 'data_hora' and (d.hour or d.minute):
            return d.strftime('%d/%m/%Y %H:%M') if x >= 1 else d.strftime('%H:%M')
        return d.strftime('%d/%m/%Y')
    if x.is_integer() and abs(x) < 1e15:
        return str(int(x))  # sem separador de milhar: muito código (CNPJ, nota, ano) vem como número
    return f'{x:.10f}'.rstrip('0').rstrip('.').replace('.', ',')


def _aba(zf, caminho, textos, formatos):
    parte = _abrir_parte(zf, caminho)
    if parte is None:
        return {'linhas': [], 'mais_linhas': False, 'mais_colunas': False}
    linhas, mais_linhas, mais_colunas = [], False, False
    proxima = 1  # número (1-based) da próxima linha esperada: linhas puladas no XML viram linhas vazias
    with parte:
        for _, no in ET.iterparse(parte, events=('end',)):
            if no.tag != f'{_NS}row':
                continue
            numero = int(no.get('r') or proxima)
            while proxima < numero and len(linhas) < MAX_LINHAS:
                linhas.append([])
                proxima += 1
            if len(linhas) >= MAX_LINHAS:
                mais_linhas = True
                break
            celulas = {}
            for i, c in enumerate(no.iter(f'{_NS}c')):
                m = _REF.match(c.get('r') or '')
                col = _coluna(m.group(1)) if m else i
                if col >= MAX_COLUNAS:
                    mais_colunas = True
                    continue
                celulas[col] = _celula(c, textos, formatos)[:MAX_CELULA]
            linhas.append([celulas.get(i, '') for i in range(max(celulas) + 1)] if celulas else [])
            proxima = numero + 1
            no.clear()
    return {'linhas': _aparar(linhas), 'mais_linhas': mais_linhas, 'mais_colunas': mais_colunas}


def _celula(c, textos, formatos):
    tipo = c.get('t') or 'n'
    if tipo == 'inlineStr':
        is_ = c.find(f'{_NS}is')
        return _texto_de(is_) if is_ is not None else ''
    v = c.find(f'{_NS}v')
    valor = v.text if v is not None and v.text is not None else ''
    if tipo == 's':
        try:
            return textos[int(valor)]
        except (ValueError, IndexError):
            return ''
    if tipo == 'b':
        return 'VERDADEIRO' if valor == '1' else 'FALSO'
    if tipo in ('str', 'e') or valor == '':
        return valor
    return _numero(valor, int(c.get('s') or 0), formatos)


def _aparar(linhas):
    """Tira as linhas vazias do fim e iguala a largura (a tabela fica retangular)."""
    while linhas and not any(linhas[-1]):
        linhas.pop()
    largura = max((len(l) for l in linhas), default=0)
    return [l + [''] * (largura - len(l)) for l in linhas]
