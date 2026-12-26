"""Configurações que o admin muda pela tela Uso e custos (seção Configurações): crédito mensal, limite padrão por
pessoa e modelo de cada agente.

Ficam em dados/config_admin.json (fora do git; PAINEL_AGENTES_CONFIG aponta outro arquivo). Precedência de cada
valor: o da tela > a variável de ambiente (.env) > o padrão do código. O .env nunca é
editado pela tela. O arquivo é relido quando muda (vale na hora, sem reiniciar).
"""
import json
import os
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# chave -> (variável de ambiente, padrão do código, mínimo, máximo)
NUMEROS = {
    'credito_mensal_usd': ('CREDITO_MENSAL_USD', 20.0, 1.0, 10000.0),
    'limite_mensal_usuario_usd': ('LIMITE_MENSAL_USUARIO_USD', 2.0, 0.0, 1000.0),
}
VAR_MODELO = 'AGENTE_MODELO'
MODELO_PADRAO = 'claude-opus-5-5'

_cache = {'chave': None, 'dados': {}}
_lock = threading.Lock()
_escrita_lock = threading.Lock()  # gravar(): ler + mudar + escrever de uma vez (dois admins ao mesmo tempo)


class Recusado(Exception):
    pass


def arquivo():
    return Path(os.environ.get('PAINEL_AGENTES_CONFIG') or BASE_DIR / 'dados' / 'config_admin.json')


def ler():
    """O que a tela gravou ({} se nada). Arquivo ilegível conta como vazio (o painel continua com o ambiente)."""
    caminho = arquivo()
    try:
        st = caminho.stat()
    except FileNotFoundError:
        return {}
    chave = (str(caminho), st.st_mtime_ns, st.st_size)
    with _lock:
        if _cache['chave'] != chave:
            try:
                dados = json.loads(caminho.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                dados = {}
            _cache['dados'] = dados if isinstance(dados, dict) else {}
            _cache['chave'] = chave
        return json.loads(json.dumps(_cache['dados']))


def _numero_do_ambiente(var):
    try:
        texto = os.environ.get(var)
        return float(texto) if texto else None
    except ValueError:
        return None


def numero(chave):
    """(valor, origem) com origem 'tela', 'ambiente' ou 'padrão'."""
    var, padrao, _, _ = NUMEROS[chave]
    tela = ler().get(chave)
    if isinstance(tela, (int, float)) and not isinstance(tela, bool):
        return float(tela), 'tela'
    do_ambiente = _numero_do_ambiente(var)
    if do_ambiente is not None:
        return do_ambiente, 'ambiente'
    return padrao, 'padrão'


def modelo(agente=None):
    """(modelo, origem) do agente: o da tela para ele > AGENTE_MODELO > padrão do código."""
    tela = (ler().get('modelos') or {}).get(agente) if agente else None
    if isinstance(tela, str) and tela:
        return tela, 'tela'
    if os.environ.get(VAR_MODELO):
        return os.environ[VAR_MODELO], 'ambiente'
    return MODELO_PADRAO, 'padrão'


def resumo(agentes, modelos_validos):
    """Tudo para a tela: cada valor com a origem, o que vale sem a tela (ambiente ou padrão) e os limites."""
    saida = {'numeros': {}, 'modelos': {}, 'modelos_validos': list(modelos_validos)}
    for chave, (var, padrao, minimo, maximo) in NUMEROS.items():
        valor, origem = numero(chave)
        sem_tela = _numero_do_ambiente(var)
        saida['numeros'][chave] = {'valor': valor, 'origem': origem, 'variavel': var, 'minimo': minimo,
                                   'maximo': maximo, 'sem_tela': padrao if sem_tela is None else sem_tela,
                                   'sem_tela_origem': 'padrão' if sem_tela is None else 'ambiente'}
    sem_tela = os.environ.get(VAR_MODELO)
    for nome in agentes:
        valor, origem = modelo(nome)
        saida['modelos'][nome] = {'valor': valor, 'origem': origem, 'variavel': VAR_MODELO,
                                  'sem_tela': sem_tela or MODELO_PADRAO,
                                  'sem_tela_origem': 'ambiente' if sem_tela else 'padrão'}
    return saida


def gravar(mudancas, agentes, modelos_validos):
    """mudancas = {credito_mensal_usd?: número | None, limite_mensal_usuario_usd?: número | None,
    modelos?: {agente: modelo | None}}. None (ou '') tira o valor da tela: volta ao ambiente / padrão.
    Devolve [(campo, antes, depois)] do que mudou de fato. Levanta Recusado com a mensagem para a tela."""
    if not isinstance(mudancas, dict):
        raise Recusado('Pedido inválido.')
    with _escrita_lock:
        return _gravar(mudancas, agentes, modelos_validos)


def _gravar(mudancas, agentes, modelos_validos):
    with _lock:
        _cache['chave'] = None
    atual = ler()
    novo = json.loads(json.dumps(atual))
    for chave, (_, _, minimo, maximo) in NUMEROS.items():
        if chave not in mudancas:
            continue
        v = mudancas[chave]
        if v is None or v == '':
            novo.pop(chave, None)
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise Recusado('Valor inválido.')
        try:
            v = round(float(str(v).replace(',', '.')), 2)
        except ValueError:
            raise Recusado('Valor inválido: use um número em US$.') from None
        if not minimo <= v <= maximo:
            raise Recusado(f'O valor precisa ficar entre US$ {minimo:g} e US$ {maximo:g}.')
        novo[chave] = v
    if 'modelos' in mudancas:
        pedidos = mudancas['modelos']
        if not isinstance(pedidos, dict):
            raise Recusado('Lista de modelos inválida.')
        modelos = dict(novo.get('modelos') or {})
        for agente, m in pedidos.items():
            if agente not in agentes:
                raise Recusado('Agente inválido.')
            if m in (None, ''):
                modelos.pop(agente, None)
            elif m not in modelos_validos:
                raise Recusado('Modelo inválido: escolha um dos da lista.')
            else:
                modelos[agente] = m
        if modelos:
            novo['modelos'] = modelos
        else:
            novo.pop('modelos', None)
    mudou = []
    for chave in NUMEROS:
        if atual.get(chave) != novo.get(chave):
            mudou.append((chave, atual.get(chave), novo.get(chave)))
    for agente in sorted(set((atual.get('modelos') or {})) | set((novo.get('modelos') or {}))):
        antes, depois = (atual.get('modelos') or {}).get(agente), (novo.get('modelos') or {}).get(agente)
        if antes != depois:
            mudou.append((f'modelo.{agente}', antes, depois))
    if mudou:
        _escrever(novo)
    return mudou


def _escrever(dados):
    caminho = arquivo()
    caminho.parent.mkdir(parents=True, exist_ok=True)
    temp = caminho.with_name(f'{caminho.name}.{os.getpid()}.tmp')
    temp.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding='utf-8')
    for tentativa in range(20):  # no Windows a troca falha se alguém estiver lendo naquele instante
        try:
            os.replace(temp, caminho)
            break
        except PermissionError:
            if tentativa == 19:
                temp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)
    with _lock:
        _cache['chave'] = None
