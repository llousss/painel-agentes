"""O que as ferramentas dos agentes têm em comum: conferir o que o modelo mandou e devolver erro como texto.

Tudo que vem do modelo é tratado como entrada não confiável: tipo, tamanho e formato são conferidos antes de virar
parâmetro de consulta. O erro volta como mensagem para o próprio modelo corrigir o pedido.
"""
import logging
import re
import unicodedata
from datetime import date, datetime, timedelta

import banco

log = logging.getLogger('painel.ferramentas')

MAX_LISTA = 30          # linhas de detalhe que vão para o modelo; os totais somam tudo
MAX_DIAS = 366


class EntradaInvalida(ValueError):
    """Pedido do modelo fora do formato: a mensagem volta para ele."""


def esquema(propriedades=None, obrigatorias=()):
    return {'type': 'object', 'properties': propriedades or {}, 'required': list(obrigatorias),
            'additionalProperties': False}


def sem_acento(texto):
    return ''.join(c for c in unicodedata.normalize('NFD', str(texto or '').casefold())
                   if unicodedata.category(c) != 'Mn')


def limpo(entrada, permitidos):
    """A entrada como dicionário, só com campos conhecidos."""
    if not isinstance(entrada, dict):
        raise EntradaInvalida('A entrada precisa ser um objeto.')
    estranhos = sorted(set(entrada) - set(permitidos))
    if estranhos:
        raise EntradaInvalida(f'Campo desconhecido: {", ".join(estranhos)}.')
    return entrada


def texto(entrada, campo, minimo=2, maximo=60):
    valor = entrada.get(campo)
    if not isinstance(valor, str) or not minimo <= len(valor.strip()) <= maximo:
        raise EntradaInvalida(f'"{campo}" precisa ser um texto de {minimo} a {maximo} caracteres.')
    return ' '.join(valor.split())


def inteiro(entrada, campo, minimo, maximo, padrao=None):
    valor = entrada.get(campo, padrao)
    if isinstance(valor, str) and valor.strip().isdigit():
        valor = int(valor)
    if isinstance(valor, bool) or not isinstance(valor, int) or not minimo <= valor <= maximo:
        raise EntradaInvalida(f'"{campo}" precisa ser um número inteiro de {minimo} a {maximo}.')
    return valor


def data(entrada, campo):
    try:
        return date.fromisoformat(str(entrada.get(campo) or ''))
    except ValueError:
        raise EntradaInvalida(f'"{campo}" precisa ser uma data AAAA-MM-DD.') from None


def periodo(entrada):
    """(de, até) incluídos, conferidos."""
    de, ate = data(entrada, 'de'), data(entrada, 'ate')
    if de > ate:
        raise EntradaInvalida('"de" é depois de "ate".')
    if (ate - de).days > MAX_DIAS:
        raise EntradaInvalida(f'O período pode ter no máximo {MAX_DIAS} dias.')
    return de, ate


def dia_seguinte(d):
    return (d + timedelta(days=1)).isoformat()


def como_like(termo):
    """Termo de busca para LIKE, sem deixar o modelo usar curinga."""
    limpo_ = ' '.join(re.sub(r'[%_\[\]]', ' ', sem_acento(termo)).split())
    if len(limpo_) < 2:
        raise EntradaInvalida('A busca precisa de pelo menos 2 letras ou números.')
    return f'%{limpo_}%'


def cortar(linhas):
    return {'lista': linhas[:MAX_LISTA], 'cortado': len(linhas) > MAX_LISTA}


def somar(linhas, campo='valor'):
    return round(sum(l[campo] or 0 for l in linhas), 2)


def agora():
    return datetime.now().isoformat(sep=' ', timespec='minutes')


def rodar(executores, nome, entrada):
    """(resultado, erro): roda a ferramenta; nenhuma exceção sai daqui."""
    funcao = executores.get(nome)
    if not funcao:
        return None, f'Ferramenta desconhecida: {nome}.'
    try:
        return funcao(entrada or {}), None
    except (EntradaInvalida, banco.ErroBanco) as erro:
        return None, str(erro)
    except Exception:
        log.exception('Ferramenta %s falhou', nome)
        return None, 'A consulta falhou no painel. O TI pode ver o motivo no log.'


# --- cadastro de clientes: a mesma ferramenta nos dois agentes ---
CLIENTE = {
    'name': 'buscar_cliente',
    'description': 'Procura clientes no cadastro por parte do nome ou pelo documento completo. Devolve o código, '
                   'usado para filtrar outras consultas.',
    'input_schema': esquema({'busca': {'type': 'string', 'description': 'Parte do nome, ou o documento'}}, ['busca']),
}


def buscar_cliente(entrada):
    busca = texto(limpo(entrada, {'busca'}), 'busca')
    linhas = banco.consultar('clientes', [como_like(busca), re.sub(r'\D', '', busca) or '-'])
    for l in linhas:
        l['ativo'] = bool(l['ativo'])
    return {'encontrados': len(linhas)} | cortar(linhas)
