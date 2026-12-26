"""Anexos do botão "Resposta errada": prints, PDF, planilhas e textos que a pessoa manda para o TI conferir a
resposta (ex.: o relatório que mostra o número certo).

Os arquivos ficam em dados/anexos/<turno>/ (ao lado do painel.db, fora do git) com nome sorteado; o nome original
fica só no banco. Só entram os tipos da lista abaixo, e o começo do arquivo tem que bater com o tipo (um .pdf que
não começa com %PDF é recusado). Imagens e PDF abrem no navegador; o resto sempre baixa."""
import re
import secrets
from pathlib import Path

import registro

LIMITE_ARQUIVO = 10 * 1024 * 1024   # por arquivo
MAX_POR_RESPOSTA = 5                # somando os que já estavam

_OLE = (b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1',)   # .xls/.doc antigos
_ZIP = (b'PK\x03\x04',)                           # .xlsx/.docx
# extensão -> (tipo MIME, começos aceitos; None = texto)
TIPOS = {
    '.png': ('image/png', (b'\x89PNG\r\n\x1a\n',)),
    '.jpg': ('image/jpeg', (b'\xff\xd8\xff',)),
    '.jpeg': ('image/jpeg', (b'\xff\xd8\xff',)),
    '.gif': ('image/gif', (b'GIF87a', b'GIF89a')),
    '.webp': ('image/webp', (b'RIFF',)),
    '.pdf': ('application/pdf', (b'%PDF-',)),
    '.xlsx': ('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', _ZIP),
    '.docx': ('application/vnd.openxmlformats-officedocument.wordprocessingml.document', _ZIP),
    '.xls': ('application/vnd.ms-excel', _OLE),
    '.doc': ('application/msword', _OLE),
    '.csv': ('text/csv', None),
    '.txt': ('text/plain', None),
}
NO_NAVEGADOR = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.pdf'}
IMAGENS = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}


class Recusado(Exception):
    """Arquivo que não entra (tipo, tamanho, conteúdo): a mensagem vai para a pessoa."""


def pasta_raiz():
    return registro.arquivo().parent / 'anexos'


def extensao(nome):
    return Path(nome).suffix.lower()


def nome_limpo(nome):
    """Só o nome (sem pasta), sem caracteres de controle, até 120 caracteres mantendo a extensão."""
    nome = str(nome or '').replace('\\', '/').rsplit('/', 1)[-1]
    nome = ' '.join(re.sub(r'[\x00-\x1f\x7f"<>|:*?]', ' ', nome).split())
    ext = extensao(nome)
    base = nome[:-len(ext)] if ext else nome
    return (base[:120 - len(ext)].strip() or 'anexo') + ext


def ler(arquivo):
    """Valida um arquivo do request (werkzeug FileStorage) e devolve (nome, conteúdo). Levanta Recusado."""
    nome = nome_limpo(arquivo.filename)
    ext = extensao(nome)
    if ext not in TIPOS:
        raise Recusado(f'"{nome}": tipo não aceito. Use print (PNG/JPG), PDF, Excel, Word, CSV ou TXT.')
    conteudo = arquivo.stream.read(LIMITE_ARQUIVO + 1)
    if len(conteudo) > LIMITE_ARQUIVO:
        raise Recusado(f'"{nome}" passa de {LIMITE_ARQUIVO // (1024 * 1024)} MB.')
    if not conteudo:
        raise Recusado(f'"{nome}" está vazio.')
    comecos = TIPOS[ext][1]
    if comecos is None:
        if b'\x00' in conteudo[:8192]:
            raise Recusado(f'"{nome}" não é um arquivo de texto.')
    elif not conteudo.startswith(comecos) or (ext == '.webp' and conteudo[8:12] != b'WEBP'):
        raise Recusado(f'"{nome}" não é um arquivo {ext[1:].upper()} de verdade.')
    return nome, conteudo


def gravar(turno_id, nome, conteudo):
    """Grava no disco e devolve o caminho relativo à pasta de anexos (o que vai para o banco)."""
    pasta = pasta_raiz() / str(int(turno_id))
    pasta.mkdir(parents=True, exist_ok=True)
    relativo = f'{int(turno_id)}/{secrets.token_hex(12)}{extensao(nome)}'
    (pasta_raiz() / relativo).write_bytes(conteudo)
    return relativo


def caminho(relativo):
    """Caminho absoluto de um anexo gravado; None se saiu da pasta ou não existe."""
    raiz = pasta_raiz().resolve()
    alvo = (raiz / relativo).resolve()
    if raiz not in alvo.parents or not alvo.is_file():
        return None
    return alvo


def apagar(relativos):
    """Apaga os arquivos (e a pasta do turno se ficar vazia). Falha ao apagar não derruba nada."""
    for rel in relativos:
        alvo = caminho(rel)
        if alvo:
            try:
                alvo.unlink()
            except OSError:
                pass
            try:
                alvo.parent.rmdir()  # só some se estiver vazia
            except OSError:
                pass

