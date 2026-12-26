"""Correção de resposta errada: o admin manda a resposta marcada para a fila de pedidos (tipo 'correcao'), com
o comentário, os anexos e as consultas com parâmetros no texto para o Claude Code, e quem marcou recebe o aviso."""
from pathlib import Path

import anexos
import registro
from test_pedidos import _admin, _sugestao, app_  # noqa: F401  (fixture app_)
from test_app import entrar

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 40


def _errada(login='ana', pergunta='Quais itens da venda 123?', comentario='apareceram itens a mais', anexo=True):
    conversa = registro.criar_conversa(login, 'vendas', pergunta)
    turno = registro.abrir_turno(conversa, login, pergunta)
    registro.fechar_turno(turno, conversa, 'ok', 'São **5 itens**: 1, 2, 3, 4 e 5.',
                          [{'ferramenta': 'localizar_venda', 'entrada': {'numero': 123, 'base': 'MATRIZ'}, 'ok': True}], [])
    registro.marcar_errada(turno, login, comentario)
    if anexo:
        rel = anexos.gravar(turno, 'print.png', PNG)
        registro.incluir_anexo(turno, login, 'print.png', len(PNG), rel)
    return turno


def test_so_admin_abre_correcao_e_so_de_resposta_marcada(app_):
    turno = _errada()
    c = app_.app.test_client()
    _, csrf = entrar(c, 'ana', 'senha-da-ana-123')
    assert c.post(f'/api/uso/errada/{turno}/corrigir', json={}, headers={'X-CSRF-Token': csrf}).status_code == 403
    ti, h = _admin(app_)
    assert ti.post('/api/uso/errada/999/corrigir', json={}, headers=h).status_code == 404
    assert registro.pedidos() == []


def test_corrigir_abre_pedido_com_comentario_e_anexos(app_):
    turno = _errada()
    ti, h = _admin(app_)
    r = ti.post(f'/api/uso/errada/{turno}/corrigir', json={}, headers=h)
    assert r.status_code == 200, r.get_json()
    corpo = r.get_json()
    p = corpo['pedido']
    assert corpo['criado'] is True
    assert (p['tipo'], p['situacao'], p['titulo'], p['agente']) == ('correcao', 'andamento', 'apareceram itens a mais', 'vendas')
    s = p['perguntas'][0]
    assert s['turno_id'] == turno and s['nome'] == 'Ana' and [a['nome'] for a in s['anexos']] == ['print.png']
    # a resposta errada sai do "para conferir" e aponta para a correção
    errada = ti.get('/api/uso').get_json()['erradas'][0]
    assert errada['pedido_id'] == p['id'] and errada['pedido_situacao'] == 'andamento' and errada['conferida_em']
    # de novo: a mesma correção, sem abrir outra
    de_novo = ti.post(f'/api/uso/errada/{turno}/corrigir', json={}, headers=h).get_json()
    assert de_novo['criado'] is False and de_novo['pedido']['id'] == p['id'] and len(registro.pedidos()) == 1


def test_texto_da_correcao_para_o_claude_code(app_):
    turno = _errada()
    ti, h = _admin(app_)
    pid = ti.post(f'/api/uso/errada/{turno}/corrigir', json={}, headers=h).get_json()['pedido']['id']
    texto = ti.get(f'/api/pedidos/{pid}/texto').get_json()['texto']
    assert f'corrigir a resposta errada do pedido nº {pid}' in texto
    assert 'O que estava errado (comentário de quem marcou): apareceram itens a mais' in texto
    assert '(marcada como errada)' in texto and 'São **5 itens**' in texto
    assert '- localizar_venda' in texto and '"numero": 123' in texto
    caminho = next(l for l in texto.splitlines() if 'print.png:' in l).split('print.png: ', 1)[1]
    assert Path(caminho).is_file() and Path(caminho).read_bytes() == PNG
    assert 'Reproduza' in texto and 'quem marcou a resposta como errada recebe o aviso' in texto
    assert 'Consultas que o agente' in texto


def test_resolver_avisa_quem_marcou_e_o_chat_mostra_corrigida(app_):
    turno = _errada()
    ti, h = _admin(app_)
    pid = ti.post(f'/api/uso/errada/{turno}/corrigir', json={}, headers=h).get_json()['pedido']['id']
    conversa = registro.turno_completo(turno)['conversa_id']
    assert registro.turnos(conversa)[0]['correcao'] == 'andamento'
    assert registro.avisos('ana') == []
    ti.post(f'/api/pedidos/{pid}', json={'situacao': 'resolvido'}, headers=h)
    aviso = registro.avisos('ana')
    assert len(aviso) == 1 and aviso[0]['correcao'] is True and aviso[0]['pergunta'] == 'Quais itens da venda 123?'
    t = registro.turnos(conversa)[0]
    assert t['correcao'] == 'resolvido' and t['correcao_em']


def test_marcar_de_novo_depois_de_corrigida_permite_nova_correcao(app_):
    turno = _errada(anexo=False)
    ti, h = _admin(app_)
    pid = ti.post(f'/api/uso/errada/{turno}/corrigir', json={}, headers=h).get_json()['pedido']['id']
    registro.marcar_errada(turno, 'ana', 'ainda tem itens a mais')     # correção aberta: o comentário vai junto
    assert registro.pedido(pid)['perguntas'][0]['falta'] == 'ainda tem itens a mais'
    ti.post(f'/api/pedidos/{pid}', json={'situacao': 'resolvido'}, headers=h)
    registro.marcar_errada(turno, 'ana', 'continua errado')           # depois de resolvida: volta para o admin
    assert registro.correcao_do_turno(turno) == {'correcao': None, 'correcao_em': None}
    errada = ti.get('/api/uso').get_json()['erradas'][0]
    assert errada['pedido_id'] is None and errada['conferida_em'] is None
    novo = ti.post(f'/api/uso/errada/{turno}/corrigir', json={}, headers=h).get_json()
    assert novo['criado'] is True and novo['pedido']['id'] != pid and novo['pedido']['titulo'] == 'continua errado'


def test_consulta_que_faltou_nao_cai_dentro_da_correcao(app_):
    turno = _errada(anexo=False)
    ti, h = _admin(app_)
    pid = ti.post(f'/api/uso/errada/{turno}/corrigir', json={}, headers=h).get_json()['pedido']['id']
    _sugestao('ana', 'Quais itens da venda 123?', 'itens por venda')
    outros = [p for p in registro.pedidos() if p['id'] != pid]
    assert len(outros) == 1 and outros[0]['tipo'] == '' and len(registro.pedido(pid)['perguntas']) == 1


def test_juntar_correcoes_leva_a_resposta_errada_junto(app_):
    a = _errada(anexo=False)
    b = _errada(pergunta='itens da venda 123', anexo=False)
    ti, h = _admin(app_)
    pa = ti.post(f'/api/uso/errada/{a}/corrigir', json={}, headers=h).get_json()['pedido']['id']
    pb = ti.post(f'/api/uso/errada/{b}/corrigir', json={}, headers=h).get_json()['pedido']['id']
    assert ti.post(f'/api/pedidos/{pa}/juntar', json={'destino': pb}, headers=h).status_code == 200
    erradas = {e['turno_id']: e['pedido_id'] for e in ti.get('/api/uso').get_json()['erradas']}
    assert erradas == {a: pb, b: pb}


def test_sem_comentario_tem_titulo_padrao(app_):
    turno = _errada(comentario='', anexo=False)
    ti, h = _admin(app_)
    p = ti.post(f'/api/uso/errada/{turno}/corrigir', json={}, headers=h).get_json()['pedido']
    assert p['titulo'] == 'Resposta marcada como errada (sem comentário)'
