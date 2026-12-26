"""Texto de um pedido da fila "Pedidos e correções", pronto para colar numa sessão do Claude Code.

Leva o que a sessão precisa para começar sem perguntar de novo: as perguntas, o que o agente disse que faltou, a
resposta que ele deu, as consultas que já existem e os padrões do projeto para consulta nova. Numa correção (resposta
marcada como errada): o comentário de quem marcou, os anexos com o caminho no disco e as consultas com os parâmetros.
"""
import json

TIPOS = {
    '': 'ainda não classificado: descubra se é consulta nova ou ajuste numa consulta que já existe',
    'consulta_nova': 'consulta nova',
    'ajuste': 'ajuste numa consulta que já existe (filtro, campo ou período novo)',
    'acesso': 'acesso a outro agente (a pergunta é de outro agente que a pessoa não usa)',
    'sem_dado': 'dado que não existe no ERP',
    'atalho': 'atalho ou relatório fixo: a pergunta se repete muito (aba Análise); avalie uma resposta pronta, um '
              'relatório fixo ou uma consulta dedicada que deixe a resposta mais barata e mais rápida',
    'correcao': 'correção de resposta errada: a pessoa marcou a resposta do agente como errada e o TI mandou corrigir',
}
MAX_RESPOSTA = 1200
MAX_RESPOSTA_CORRECAO = 6000  # na correção a resposta errada inteira é a prova do problema
MAX_ENTRADA = 400


def _quando(t):
    return f'{t[8:10]}/{t[5:7]} {t[11:16]}' if t and len(t) >= 16 else (t or '')


def _citar(texto, limite=MAX_RESPOSTA):
    texto = (texto or '').strip()
    if len(texto) > limite:
        texto = texto[:limite].rstrip() + ' […]'
    return '\n'.join(f'   > {linha}' if linha.strip() else '   >' for linha in texto.splitlines()) or '   > (sem texto)'


def para_claude_code(pedido, agentes, rotulos):
    """pedido: registro.pedido() com nome e base em cada pergunta; agentes: agente.AGENTES; rotulos: agente.rotulos()."""
    nome = pedido['agente']
    a = agentes.get(nome)
    correcao = pedido.get('tipo') == 'correcao'
    linhas = [
        'No painel de agentes, '
        + (f'corrigir a resposta errada do pedido nº {pedido["id"]} da fila "Pedidos e correções" (tela Uso e custos).'
           if correcao else
           f'resolver o pedido nº {pedido["id"]} da fila "Pedidos e correções" (tela Uso e custos).'),
        '',
        f'Agente onde perguntaram: {a.titulo if a else nome} ({nome})',
    ]
    resposta = pedido.get('agente_resposta')
    if resposta and resposta != nome:
        b = agentes.get(resposta)
        linhas.append(f'Agente que deve responder: {b.titulo if b else resposta} ({resposta})')
    rotulo = ('Por que entrou na fila' if pedido.get('tipo') == 'atalho' else
              'O que estava errado (comentário de quem marcou)' if correcao else 'O que faltou (segundo o agente)')
    linhas += [f'Tipo: {TIPOS.get(pedido.get("tipo") or "", pedido.get("tipo"))}', f'{rotulo}: {pedido["titulo"]}']
    if pedido.get('nota'):
        linhas.append(f'Anotação do TI: {pedido["nota"]}')
    perguntas = pedido.get('perguntas') or []
    linhas += ['', f'Perguntas ({len(perguntas)}):']
    for i, s in enumerate(perguntas, 1):
        quem = s.get('nome') or s['login']
        base = f', base padrão {s["base"]}' if s.get('base') else ''
        linhas.append(f'{i}. "{s["pergunta"]}" ({quem}, {_quando(s["criado_em"])}, agente {s["agente"]}{base})')
        if s['falta'] != pedido['titulo']:
            linhas.append(f'   {"Comentário de quem marcou" if correcao else "O que faltou"}: {s["falta"]}')
        if correcao:
            linhas += [f'   Turno {s["turno_id"]} (abrir pela tela Uso e custos ou em dados/painel.db, tabelas turnos e '
                       'ferramentas).', '   Resposta que o agente deu (marcada como errada):',
                       _citar(s.get('resposta'), MAX_RESPOSTA_CORRECAO)]
            linhas += _consultas_com_parametros(s.get('consultas') or [], rotulos)
            linhas += _anexos(s.get('anexos') or [])
            continue
        linhas += ['   Resposta que o agente deu:', _citar(s.get('resposta'))]
        usadas = [rotulos.get(c['ferramenta'], c['ferramenta']) for c in s.get('consultas') or []]
        linhas.append(f'   Consultas usadas: {", ".join(dict.fromkeys(usadas)) or "nenhuma"}')
    for n in dict.fromkeys([resposta or nome, nome] + [s['agente'] for s in perguntas]):
        ag = agentes.get(n)
        if ag:
            existentes = [d['name'] for d in ag.definicoes if d['name'] != 'registrar_sugestao']
            linhas += ['', f'Consultas que o agente {ag.titulo} já tem: {", ".join(existentes)}.']
    if correcao:
        linhas += _como_corrigir(pedido['id'])
        return '\n'.join(linhas)
    linhas += [
        '',
        'Como resolver (padrões do projeto):',
        '1. Veja antes se uma consulta que já existe resolve com um filtro, campo ou período novo (ajuste) em vez '
        'de criar outra ferramenta.',
        '2. SQL só SELECT, parametrizado (?), registrado em CONSULTAS como os outros de banco.py; valide '
        'no ERP antes (colunas, um exemplo conferido e o tempo da consulta).',
        '3. Ajuste as instruções do agente em agente.py só no necessário; testes em tests/ e a suíte inteira passando.',
        '4. Teste com a pergunta original na API.',
        f'Depois de publicado, use "Testar de novo" no pedido {pedido["id"]} e marque como resolvido'
        + (' (pedido de atalho não manda aviso: quem perguntou já teve resposta).' if pedido.get('tipo') == 'atalho'
           else ': quem perguntou recebe o aviso no chat.'),
    ]
    return '\n'.join(linhas)


def _consultas_com_parametros(consultas, rotulos):
    if not consultas:
        return ['   Consultas usadas: nenhuma (o agente respondeu sem consultar o ERP).']
    saida = ['   Consultas usadas, na ordem, com os parâmetros que o agente passou:']
    for c in consultas:
        entrada = json.dumps(c.get('entrada') or {}, ensure_ascii=False)
        if len(entrada) > MAX_ENTRADA:
            entrada = entrada[:MAX_ENTRADA] + '…'
        nome = c['ferramenta']
        rotulo = rotulos.get(nome)
        situacao = '' if c.get('ok', True) else ' (deu erro)'
        saida.append(f'   - {nome}{f" ({rotulo})" if rotulo and rotulo != nome else ""}: {entrada}{situacao}')
    return saida


def _anexos(anexos):
    if not anexos:
        return []
    saida = ['   Anexos de quem marcou (abra e confira, o print costuma mostrar o certo):']
    for a in anexos:
        saida.append(f'   - {a["nome"]}: {a.get("caminho") or "(arquivo não encontrado no disco)"}')
    return saida


def _como_corrigir(pedido_id):
    return [
        '',
        'Como corrigir (padrões do projeto):',
        '1. Reproduza: rode no ERP a mesma consulta com os mesmos parâmetros e compare com o comentário e os anexos. '
        'Ache a linha a mais, a que faltou ou o número diferente.',
        '2. Ache a causa e corrija na origem:',
        '   - SQL da consulta (filtro de situação, cancelado, período, JOIN que duplica linha) em banco.py ou '
        'ferramentas_*.py. SQL só SELECT, parametrizado (?);',
        '   - regra de negócio que o agente não conhecia: instruções do agente em agente.py, só o necessário;',
        '   - o agente interpretou mal ou escolheu a consulta errada: descrição da ferramenta ou instruções.',
        '   Se a resposta estava certa e quem marcou se enganou, não mude nada: anote no pedido e descarte.',
        '3. Um teste em tests/ que reproduza o erro, e a suíte inteira passando.',
        '4. Teste com a pergunta original na API e confira com o anexo.',
        f'Depois de publicado, use "Testar de novo" no pedido {pedido_id} e marque como resolvido: quem marcou a '
        'resposta como errada recebe o aviso no chat.',
    ]
