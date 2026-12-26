"""Modelo simulado da demonstração: imita client.beta.messages.create() sem chave, sem rede e sem custo.

Não é uma IA: escolhe a ferramenta por palavras da pergunta e monta a resposta com um modelo de texto, a partir do
resultado que a ferramenta trouxe. O resto do caminho é o de verdade: agente.responder() recebe o pedido de
ferramenta, confere a base e a entrada, roda o SQL e registra a consulta. Os tokens são estimados pelo tamanho do
texto, só para as telas de custo terem o que mostrar.
"""
import json
import re
import time
from datetime import date, timedelta
from types import SimpleNamespace

from ferramentas_comuns import sem_acento

CLIENTES = ('aurora', 'girassol', 'horizonte', 'modelo', 'boa praca', 'primavera', 'bem viver', 'arco-iris', 'beira-rio',
            'saber mais')
PRODUTOS = ('papel', 'caneta', 'marcador', 'caderno', 'pasta', 'toner', 'etiqueta')


class Bloco(SimpleNamespace):
    def to_dict(self):
        return dict(self.__dict__)


def reais(v):
    return 'R$ ' + f'{v:,.2f}'.replace(',', '_').replace('.', ',').replace('_', '.')


def dia(texto):
    return f'{texto[8:10]}/{texto[5:7]}/{texto[:4]}' if texto else '-'


def _tabela(cabecalho, linhas):
    return '\n'.join(['| ' + ' | '.join(cabecalho) + ' |', '|' + ' --- |' * len(cabecalho)]
                     + ['| ' + ' | '.join(str(c) for c in l) + ' |' for l in linhas])


# --- pergunta -> ferramenta ---
def escolher(pergunta, ferramentas):
    """(ferramenta, entrada) para a pergunta, entre as que o agente tem."""
    p = sem_acento(pergunta)
    tem = lambda *palavras: any(x in p for x in palavras)  # noqa: E731
    cliente = next((c for c in CLIENTES if c in p), None)
    if tem('codigo do cliente', 'cadastro') and cliente:
        return 'buscar_cliente', {'busca': cliente}
    if 'cobrancas_em_aberto' in ferramentas:
        if tem('despesa', 'pagar'):
            return 'despesas_a_pagar', {'dias': 0 if tem('vencida') else 7}
        if tem('recebemos', 'recebido', 'recebimento'):
            return 'cobrancas_recebidas', {'de': (date.today() - timedelta(days=7)).isoformat(), 'ate': date.today().isoformat()}
        if tem('cobranca', 'receber', 'vencid'):
            if cliente:
                return 'buscar_cliente', {'busca': cliente}
            return 'cobrancas_em_aberto', {'so_vencidas': True} if tem('vencid') else {}
        if tem('vendemos', 'vendas'):
            return 'vendas_do_periodo', {'de': date.today().replace(day=1).isoformat(), 'ate': date.today().isoformat()}
    else:
        numero = re.search(r'\b\d{5}\b', p)
        if numero:
            return 'localizar_venda', {'numero': int(numero.group())}
        if tem('minimo', 'repor'):
            return 'produtos_abaixo_do_minimo', {}
        sku = re.search(r'\b[a-z]{3}-\d{4}\b', p)
        produto = sku.group() if sku else next((x for x in PRODUTOS if x in p), None)
        if produto:
            return 'estoque_do_produto', {'produto': produto}
        if tem('atrasad', 'atraso'):
            return 'vendas_atrasadas', {}
        for palavra, situacao in (('separacao', 'SEPARACAO'), ('despachad', 'DESPACHADO'), ('abert', 'ABERTO')):
            if palavra in p:
                return 'vendas_por_situacao', {'situacao': situacao}
        if cliente:
            return 'vendas_por_situacao', {'cliente': cliente}
        if tem('situacao', 'quantas vendas', 'andamento'):
            return 'vendas_por_situacao', {}
        if tem('cobranca', 'receber', 'despesa', 'pagar'):
            return 'registrar_sugestao', {'dado_que_falta': 'cobranças e despesas', 'agente_que_responde': 'financeiro'}
    return 'registrar_sugestao', {'dado_que_falta': ' '.join(pergunta.split())[:120]}


# --- resultado -> texto ---
def _venda(r):
    if not r['encontrada']:
        return f"Não achei a venda {r['numero']}."
    return (f"A venda **{r['numero']}** ({r['cliente']}, {r['cidade']}/{r['uf']}) está em **{r['situacao']}**, prometida "
            f"para {dia(r['prometido_para'])}, no valor de {reais(r['valor'])}.\n\n"
            + _tabela(('Produto', 'Descrição', 'Quantidade', 'Total'),
                      [(i['sku'], i['descricao'], i['quantidade'], reais(i['total'])) for i in r['itens']]))


def _situacoes(r):
    if 'lista' in r:
        return (f"São **{r['total']} vendas**, somando {reais(r['valor_total'])}. Dados lidos em {dia(r['lida_em'])} "
                f"{r['lida_em'][11:]}.\n\n" + _tabela(('Venda', 'Cliente', 'Situação', 'Prometida para', 'Valor'), [
                    (l['numero'], l['cliente'], l['situacao'], dia(l['prometido_para']), reais(l['valor'])) for l in r['lista']]))
    return (f"São **{r['total']} vendas em andamento**, somando {reais(r['valor_total'])}. Dados lidos em "
            f"{dia(r['lida_em'])} {r['lida_em'][11:]}.\n\n"
            + _tabela(('Situação', 'Vendas', 'Valor'), [(s['situacao'], s['vendas'], reais(s['valor'])) for s in r['situacoes']]))


def _atrasadas(r):
    if not r['atrasadas']:
        return 'Nenhuma venda atrasada agora.'
    return (f"Há **{r['atrasadas']} vendas atrasadas**, somando {reais(r['valor_total'])}. Dados lidos em "
            f"{dia(r['lida_em'])} {r['lida_em'][11:]}.\n\n"
            + _tabela(('Venda', 'Cliente', 'Situação', 'Prometida para', 'Atraso (dias)', 'Valor'), [
                (l['numero'], l['cliente'], l['situacao'], dia(l['prometido_para']), l['dias_de_atraso'], reais(l['valor']))
                for l in r['lista']]))


def _estoque(r):
    if not r['lista']:
        return 'Não achei esse produto no estoque.'
    return 'Quantidade por depósito:\n\n' + _tabela(('Produto', 'Descrição', 'Depósito', 'Quantidade', 'Mínimo'), [
        (p['sku'], p['descricao'], d['deposito'], d['quantidade'], p['estoque_minimo']) for p in r['lista'] for d in p['depositos']])


def _minimo(r):
    if not r['lista']:
        return 'Nenhum produto está abaixo do mínimo.'
    return f"**{r['produtos']} produtos** estão abaixo do estoque mínimo:\n\n" + _tabela(
        ('Produto', 'Descrição', 'Estoque', 'Mínimo', 'Falta'),
        [(l['sku'], l['descricao'], l['quantidade'], l['estoque_minimo'], l['falta']) for l in r['lista']])


def _clientes(r):
    if not r['lista']:
        return 'Não achei esse cliente no cadastro.'
    return 'No cadastro:\n\n' + _tabela(('Código', 'Cliente', 'Cidade'),
                                        [(l['codigo'], l['nome'], f"{l['cidade']}/{l['uf']}") for l in r['lista']])


def _em_aberto(r):
    return (f"Há **{reais(r['valor_em_aberto'])}** em {r['em_aberto']} cobranças em aberto; **{reais(r['valor_vencido'])}** "
            f"já venceram ({r['vencidas']}).\n\n" + _tabela(('Cobrança', 'Cliente', 'Vencimento', 'Atraso (dias)', 'Valor'), [
                (l['numero'], l['cliente'], dia(l['vence_em']), l['dias_de_atraso'], reais(l['valor'])) for l in r['lista'][:10]]))


def _recebidas(r):
    return (f"De {dia(r['de'])} a {dia(r['ate'])} entraram **{reais(r['valor_recebido'])}** em {r['recebidas']} cobranças."
            + ('\n\n' + _tabela(('Cobrança', 'Cliente', 'Paga em', 'Valor'), [
                (l['numero'], l['cliente'], dia(l['paga_em']), reais(l['valor'])) for l in r['lista'][:10]]) if r['lista'] else ''))


def _despesas(r):
    return (f"São **{r['despesas']} despesas** a pagar, somando {reais(r['valor_total'])}; {reais(r['valor_vencido'])} já "
            'venceram.' + ('\n\n' + _tabela(('Fornecedor', 'Categoria', 'Vencimento', 'Valor'), [
                (l['fornecedor'], l['categoria'], dia(l['vence_em']) + (' (vencida)' if l['vencida'] else ''), reais(l['valor']))
                for l in r['lista']]) if r['lista'] else ''))


def _periodo(r):
    return (f"De {dia(r['de'])} a {dia(r['ate'])} foram **{r['vendas']} vendas**, somando **{reais(r['valor_total'])}**."
            + ('\n\n' + _tabela(('Cliente', 'Vendas', 'Valor'), [(l['cliente'], l['vendas'], reais(l['valor'])) for l in r['lista']])
               if r['lista'] else ''))


TEXTOS = {'localizar_venda': _venda, 'vendas_por_situacao': _situacoes, 'vendas_atrasadas': _atrasadas,
          'estoque_do_produto': _estoque, 'produtos_abaixo_do_minimo': _minimo, 'buscar_cliente': _clientes,
          'cobrancas_em_aberto': _em_aberto, 'cobrancas_recebidas': _recebidas, 'despesas_a_pagar': _despesas,
          'vendas_do_periodo': _periodo}


def redigir(nome, resultado):
    if nome == 'registrar_sugestao':
        return ('Ainda não tenho uma consulta para isso. Registrei o pedido para o TI.\n\nO modelo desta demonstração é '
                'simulado e só reconhece perguntas parecidas com os atalhos da tela inicial.')
    base = resultado.get('base')
    return (f'**Base {base}.** ' if base else '') + TEXTOS[nome](resultado)


# --- o cliente ---
class ClienteSimulado:
    """Mesmo formato de anthropic.Anthropic no que agente.py usa: .beta.messages.create(**kw)."""

    def __init__(self, espera=0.0):
        self.espera = espera
        self.beta = self
        self.messages = self

    def create(self, *, model, system, tools, messages, **_):
        time.sleep(self.espera)
        blocos, parada = self._responder(messages, {t['name']: t for t in tools})
        prefixo = (len(json.dumps(tools, ensure_ascii=False)) + sum(len(s['text']) for s in system)) // 4
        historico = len(json.dumps(messages[:-1], ensure_ascii=False)) // 4
        novo = len(json.dumps(messages[-1], ensure_ascii=False)) // 4
        saida = 60 + len(json.dumps([b.to_dict() for b in blocos], ensure_ascii=False)) // 4
        frio = len(messages) == 1  # primeira chamada da conversa: grava o prefixo no cache
        uso = SimpleNamespace(input_tokens=novo, cache_creation_input_tokens=prefixo if frio else 0,
                              cache_read_input_tokens=0 if frio else prefixo + historico, output_tokens=saida)
        return SimpleNamespace(content=blocos, stop_reason=parada, model=model, usage=uso)

    def _responder(self, messages, ferramentas):
        ultima = messages[-1]['content']
        resultados = [b for b in ultima if b.get('type') == 'tool_result']
        if not resultados:
            pergunta = ultima[0]['text'].split('\n', 1)[-1]
            nome, entrada = escolher(pergunta, ferramentas)
            base = next((b for b in ('matriz', 'norte', 'sul') if re.search(rf'\b{b}\b', sem_acento(pergunta))), None)
            if base and 'base' in ferramentas[nome]['input_schema']['properties']:
                entrada = entrada | {'base': base.upper()}
            return [self._pedir(nome, entrada, len(messages))], 'tool_use'
        pedidos = {b['id']: b for b in messages[-2]['content'] if b.get('type') == 'tool_use'}
        item = resultados[0]
        pedido = pedidos[item['tool_use_id']]
        if item.get('is_error'):
            return [Bloco(type='text', text=item['content'])], 'end_turn'
        resultado = json.loads(item['content'])
        pergunta = sem_acento(messages[-3]['content'][0].get('text', ''))
        # cobranças de um cliente: primeiro o código no cadastro, depois a consulta filtrada
        if pedido['name'] == 'buscar_cliente' and 'cobranca' in pergunta and len(resultado['lista']) == 1:
            entrada = {'codigo_cliente': resultado['lista'][0]['codigo']}
            if 'base' in pedido['input']:
                entrada['base'] = pedido['input']['base']
            return [self._pedir('cobrancas_em_aberto', entrada, len(messages))], 'tool_use'
        return [Bloco(type='text', text=redigir(pedido['name'], resultado))], 'end_turn'

    @staticmethod
    def _pedir(nome, entrada, n):
        return Bloco(type='tool_use', id=f'demo_{n}', name=nome, input=entrada)
