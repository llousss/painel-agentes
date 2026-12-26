"""Bases do ERP (uma por empresa ou filial) que os agentes consultam. Os nomes daqui são de exemplo.

Configuração no .env:
    DB_BASES=MATRIZ=erp_matriz;NORTE=erp_norte;SUL=erp_sul
    DB_BASES_ESTOQUE=MATRIZ     (bases com controle de estoque; padrão: a primeira)
Sem DB_BASES, só existe a base MATRIZ, no banco do DB_DATABASE. A primeira base é a de todos e a padrão;
as outras só para quem for liberado (usuarios.py bases <login> norte,sul) e para admin.
"""
import os
import re

NOME_VALIDO = re.compile(r'^[A-Z][A-Z0-9_]{1,14}$')
BANCO_VALIDO = re.compile(r'^[A-Za-z0-9_]{1,128}$')
EXIBICAO = {'MATRIZ': 'Matriz', 'NORTE': 'Norte', 'SUL': 'Sul'}  # como aparece nas respostas


class ConfiguracaoInvalida(ValueError):
    pass


def configuradas():
    """{nome: banco}, na ordem do .env. A primeira é a base de todos."""
    texto = (os.environ.get('DB_BASES') or '').strip()
    if not texto:
        return {'MATRIZ': os.environ.get('DB_DATABASE') or 'erp_exemplo'}
    bases = {}
    for parte in re.split(r'[;,]', texto):
        if not parte.strip():
            continue
        nome, _, banco_ = parte.partition('=')
        nome, banco_ = nome.strip().upper(), banco_.strip()
        if not NOME_VALIDO.match(nome) or not BANCO_VALIDO.match(banco_) or nome in bases:
            raise ConfiguracaoInvalida(f'DB_BASES inválido perto de "{parte.strip()}". Ex.: MATRIZ=erp_matriz;NORTE=erp_norte')
        bases[nome] = banco_
    if not bases:
        raise ConfiguracaoInvalida('DB_BASES está vazio.')
    return bases


def principal():
    return next(iter(configuradas()))


def com_estoque():
    """Bases que têm controle de estoque."""
    texto = os.environ.get('DB_BASES_ESTOQUE')
    if not texto:
        return {principal()}
    return {n.strip().upper() for n in re.split(r'[;,\s]+', texto) if n.strip()}


def exibir(nome):
    return EXIBICAO.get(nome, nome)


def normalizar(nome):
    return str(nome or '').strip().upper()


def da_pessoa(usuario):
    """(liberadas, padrão) para o usuário: a primeira base é de todos; as outras, se liberadas ou se for admin."""
    todas = list(configuradas())
    extras = {normalizar(b) for b in (usuario or {}).get('bases') or []}
    liberadas = [b for i, b in enumerate(todas) if i == 0 or (usuario or {}).get('admin') or b in extras]
    padrao = normalizar((usuario or {}).get('base'))
    return liberadas, padrao if padrao in liberadas else liberadas[0]


def resumo(liberadas, padrao):
    """Linha que vai junto com a pergunta para o modelo."""
    outras = [exibir(b) for b in liberadas if b != padrao]
    texto = f'[Base padrão desta pessoa: {exibir(padrao)}'
    texto += f'; também liberadas: {", ".join(outras)}]' if outras else '; é a única base liberada para ela]'
    return texto
