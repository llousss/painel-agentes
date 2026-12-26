"""Compara modelos num agente (Vendas e Estoque por padrão): as mesmas perguntas em cada modelo, lado a lado, com custo e tempo.

Uso (na pasta do painel, com o .env já configurado):
  python comparar_modelos.py perguntas.txt
  python comparar_modelos.py perguntas.txt --agente financeiro
  python comparar_modelos.py perguntas.txt --modelos claude-opus-5-5,claude-sonnet-5-5 --sim

perguntas.txt: uma pergunta por linha (linhas vazias e começadas com # são ignoradas).
Cada pergunta roda numa conversa nova, sem histórico, consultando o ERP de verdade (só leitura).
O gasto entra no registro do painel com o login "comparacao" (aparece na tela Uso e conta no limite do mês).
Sai um relatório HTML em dados/comparacao-AAAAMMDD-HHMM.html.
"""
import argparse
import html
import sys
import time
from datetime import datetime
from pathlib import Path

import configuracao

import agente
import config_admin
import registro

BASE_DIR = Path(__file__).resolve().parent

LOGIN = registro.LOGIN_COMPARACAO
# Tokens supostos por pergunta (entrada nova, lida do cache e saída), só para o aviso antes de gastar. O custo real
# de cada resposta é o que a API informar.
TOKENS_SUPOSTOS = (6000, 6000, 1000)


def custo_estimado(modelo):
    entrada, lido, saida = TOKENS_SUPOSTOS
    return registro.custo(modelo, entrada, 0, lido, saida)


def ler_perguntas(caminho):
    arquivo = Path(caminho)
    if not arquivo.is_file():
        sys.exit(f'Arquivo "{caminho}" não encontrado. Crie um com uma pergunta por linha '
                 f'(tem um modelo em perguntas-exemplo.txt) ou rode: python comparar_modelos.py perguntas-exemplo.txt')
    linhas = arquivo.read_text(encoding='utf-8-sig').splitlines()
    return [l.strip() for l in linhas if l.strip() and not l.strip().startswith('#')]


def rodar(pergunta, modelo, nome_agente='vendas'):
    conversa = registro.criar_conversa(LOGIN, nome_agente, f'[{modelo}] {pergunta}'[:80])
    turno = registro.abrir_turno(conversa, LOGIN, pergunta)
    inicio = time.monotonic()
    try:
        status, resposta, consultas, novas = agente.responder(agente.AGENTES[nome_agente], conversa, turno, LOGIN,
                                                              pergunta, [], modelo_usado=modelo,
                                                              agentes_pessoa=[a.titulo for a in agente.AGENTES.values()])
    except agente.Indisponivel as erro:
        status, resposta, consultas, novas = 'erro', str(erro), [], []
    segundos = time.monotonic() - inicio
    custo = registro.fechar_turno(turno, conversa, status, resposta, consultas, novas)
    return {'status': status, 'resposta': resposta, 'consultas': [c['ferramenta'] for c in consultas],
            'custo': custo, 'segundos': segundos}


def relatorio(perguntas, modelos, resultados, titulo_agente='Vendas e Estoque'):
    totais = {m: (sum(r[m]['custo'] for r in resultados), sum(r[m]['segundos'] for r in resultados)) for m in modelos}
    cab = ''.join(f'<th>{html.escape(m)}<br><small>US$ {totais[m][0]:.3f} no total · '
                  f'{totais[m][1] / max(len(perguntas), 1):.0f} s por pergunta</small></th>' for m in modelos)
    linhas = []
    for pergunta, r in zip(perguntas, resultados):
        celulas = ''.join(
            f'<td><pre>{html.escape(r[m]["resposta"] or "")}</pre><small>{html.escape(r[m]["status"])} · '
            f'US$ {r[m]["custo"]:.3f} · {r[m]["segundos"]:.0f} s · {html.escape(", ".join(r[m]["consultas"]) or "sem consulta")}'
            f'</small></td>' for m in modelos)
        linhas.append(f'<tr><th class="p">{html.escape(pergunta)}</th>{celulas}</tr>')
    return f"""<!doctype html><html lang="pt-BR"><meta charset="utf-8"><title>Comparação de modelos</title>
<style>body{{font:14px/1.45 "Segoe UI",system-ui,sans-serif;margin:24px;color:#1d1d1b}}
table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #ddd;padding:8px;vertical-align:top;text-align:left}}
th.p{{width:18%;background:#f5f5f2}}pre{{white-space:pre-wrap;font:inherit;margin:0 0 6px}}small{{color:#666}}</style>
<h1>Comparação de modelos · {html.escape(titulo_agente)}</h1>
<p>{datetime.now():%d/%m/%Y %H:%M} · {len(perguntas)} perguntas · cada uma numa conversa nova, com os dados do ERP do momento
(as respostas podem diferir também porque os dados mudaram entre uma chamada e outra).</p>
<table><tr><th>Pergunta</th>{cab}</tr>{''.join(linhas)}</table></html>"""


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('perguntas')
    parser.add_argument('--modelos', default='claude-opus-5-5,claude-sonnet-5-5')
    parser.add_argument('--agente', default='vendas', choices=sorted(agente.AGENTES))
    parser.add_argument('--sim', action='store_true', help='não pedir confirmação do gasto')
    args = parser.parse_args(argv)
    configuracao.carregar(BASE_DIR)
    credito = config_admin.numero('credito_mensal_usd')[0]
    perguntas = ler_perguntas(args.perguntas)
    modelos = [m.strip() for m in args.modelos.split(',') if m.strip()]
    if not perguntas or not modelos:
        sys.exit('Nenhuma pergunta ou modelo.')
    registro.iniciar()
    estimativa = sum(custo_estimado(m) for m in modelos) * len(perguntas)
    print(f'{len(perguntas)} perguntas x {len(modelos)} modelos. Gasto estimado: ~US$ {estimativa:.2f}.')
    if not args.sim and input('Continuar? [s/N] ').strip().lower() not in ('s', 'sim'):
        return
    resultados = []
    for i, pergunta in enumerate(perguntas, 1):
        if registro.gasto_mes() >= credito:
            print(f'Parei: o gasto do mês chegou ao crédito (US$ {credito:.2f}).')
            perguntas = perguntas[:i - 1]
            break
        resultados.append({})
        for modelo in modelos:
            print(f'[{i}/{len(perguntas)}] {modelo}: {pergunta[:60]}', flush=True)
            resultados[-1][modelo] = rodar(pergunta, modelo, args.agente)
    if not resultados:
        return
    destino = BASE_DIR / 'dados' / f'comparacao-{datetime.now():%Y%m%d-%H%M}.html'
    destino.parent.mkdir(exist_ok=True)
    destino.write_text(relatorio(perguntas, modelos, resultados, agente.AGENTES[args.agente].titulo), encoding='utf-8')
    for m in modelos:
        custo = sum(r[m]['custo'] for r in resultados)
        print(f'{m}: US$ {custo:.3f} no total, US$ {custo / len(perguntas):.3f} por pergunta')
    print(f'Relatório: {destino}')


if __name__ == '__main__':
    main(sys.argv[1:])
