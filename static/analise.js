// Aba "Análise" da tela Uso e custos (só admin), no mês escolhido no topo (o mesmo da aba Gasto do mês):
// 1) quando perguntam (mapa de calor dia da semana × hora); 2) perguntas mais repetidas, com "Virar pedido" para a
// fila (tipo atalho / relatório fixo); 3) eficiência por agente ou por modelo, ordenável, com o pior de cada
// métrica. Formatação, gaveta e fila vêm de uso.js (window.Uso). Carrega só quando a aba está aberta.
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const U = window.Uso;
  const { el, selo, dolar, num, pct, segundos, plural, quando } = U;
  // segunda a domingo (strftime('%w'): 0 = domingo)
  const DIAS = [[1, 'Segunda', 'Seg'], [2, 'Terça', 'Ter'], [3, 'Quarta', 'Qua'], [4, 'Quinta', 'Qui'],
    [5, 'Sexta', 'Sex'], [6, 'Sábado', 'Sáb'], [0, 'Domingo', 'Dom']];
  const NIVEIS = 5;
  const POUCOS = 20;  // com menos respostas que isso o p95 ainda é quase a mais lenta

  let dados = null;
  let visivel = false;
  let pendente = true;
  let geracao = 0;
  let carregadoEm = 0;
  let por = 'agente';
  const ordem = { agente: { k: 'custo_total', desc: true }, modelo: { k: 'custo_total', desc: true } };
  const inicial = window.EstadoUrl.ler('analise');
  let scripts = inicial.get('scripts') === '1';
  $('analise-scripts').checked = scripts;

  const dolar3 = (v) => `US$ ${Number(v || 0).toLocaleString('pt-BR', { minimumFractionDigits: 3, maximumFractionDigits: 3 })}`;
  const nomeGrupo = (g) => (por === 'agente' ? (dados.agentes[g] || g) : g);

  function parametros() {
    const p = new URLSearchParams();
    if (U.mes()) p.set('mes', U.mes());
    if (scripts) p.set('scripts', '1');
    return p.toString();
  }
  function gravarEndereco() { window.EstadoUrl.gravar('analise', { mes: U.mes(), scripts }); }

  function erro(texto) {
    const p = $('analise-erro');
    p.textContent = texto;
    p.hidden = !texto;
  }

  async function carregar() {
    const minha = ++geracao;
    pendente = false;
    gravarEndereco();
    try {
      const r = await U.api(`/api/uso/analise?${parametros()}`);
      if (minha !== geracao) return;
      dados = r;
      carregadoEm = Date.now();
      erro('');
      desenharCalor();
      desenharRepetidas();
      desenharEficiencia();
    } catch (e) {
      if (minha !== geracao || e.message === 'sessão') return;
      erro(`Não deu para carregar a análise (${e.message}). Tente “Atualizar”.`);
    }
  }

  // --- 1. mapa de calor ---
  function nivel(v, maior) { return v > 0 ? Math.max(1, Math.ceil((v / maior) * NIVEIS)) : 0; }

  function desenharCalor() {
    const celulas = {};
    let total = 0;
    let maior = 0;
    dados.mapa_calor.forEach((c) => {
      celulas[`${c.dia_semana}-${c.hora}`] = c;
      total += c.perguntas;
      maior = Math.max(maior, c.perguntas);
    });
    const tab = $('mapa-calor');
    tab.innerHTML = '';
    const legenda = $('legenda-calor');
    legenda.innerHTML = '';
    if (!total) {
      $('calor-sub').textContent = 'Nenhuma pergunta no mês.';
      const tr = el('tr');
      const td = el('td', 'vazia', 'Sem perguntas para mostrar.');
      tr.append(td);
      tab.append(tr);
      return;
    }
    const cap = el('caption', 'visualmente-oculto', 'Perguntas por dia da semana (linhas) e hora (colunas), com o custo de cada célula');
    tab.append(cap);
    const thead = el('thead');
    const trh = el('tr');
    trh.append(el('th', 'mc-canto'));
    for (let h = 0; h < 24; h += 1) {
      const th = el('th', 'mc-hora', String(h));
      th.scope = 'col';
      th.setAttribute('aria-label', `${h}h`);
      trh.append(th);
    }
    const thT = el('th', 'mc-total', 'Total');
    thT.scope = 'col';
    trh.append(thT);
    thead.append(trh);
    tab.append(thead);
    const tbody = el('tbody');
    const porHora = Array(24).fill(0);
    let pico = null;
    DIAS.forEach(([dia, nome, curto]) => {
      const tr = el('tr');
      const th = el('th', 'mc-dia');
      th.scope = 'row';
      th.append(el('span', '', curto));
      th.title = nome;
      th.setAttribute('aria-label', nome);
      tr.append(th);
      let soma = 0;
      for (let h = 0; h < 24; h += 1) {
        const c = celulas[`${dia}-${h}`];
        const v = c ? c.perguntas : 0;
        soma += v;
        porHora[h] += v;
        if (c && (!pico || v > pico.perguntas)) pico = { ...c, nome };
        const td = el('td', `mc-cel mc-n${nivel(v, maior)}`);
        if (v) {
          td.append(el('span', 'mc-valor', num(v)));
          td.lastChild.setAttribute('aria-hidden', 'true');
          td.append(el('span', 'visualmente-oculto', `${nome}, ${h}h: ${plural(v, 'pergunta', 'perguntas')}, ${dolar(c.custo)}`));
          td.dataset.dica = JSON.stringify({ nome, h, v, custo: c.custo });
        } else {
          td.append(el('span', 'visualmente-oculto', `${nome}, ${h}h: nenhuma`));
        }
        tr.append(td);
      }
      tr.append(el('td', 'mc-total num-tab', soma ? num(soma) : '—'));
      tbody.append(tr);
    });
    tab.append(tbody);
    const tfoot = el('tfoot');
    const trf = el('tr');
    const thf = el('th', 'mc-dia', 'Total');
    thf.scope = 'row';
    trf.append(thf);
    porHora.forEach((v, h) => {
      const td = el('td', 'mc-total num-tab', v ? num(v) : '');
      td.setAttribute('aria-label', `${h}h: ${plural(v, 'pergunta', 'perguntas')}`);
      trf.append(td);
    });
    trf.append(el('td', 'mc-total num-tab', num(total)));
    tfoot.append(trf);
    tab.append(tfoot);

    // legenda: faixas de quantidade (a cor e o número na célula dizem o mesmo)
    legenda.append(el('span', '', 'Menos'));
    for (let n = 1; n <= NIVEIS; n += 1) {
      const de = Math.floor(((n - 1) / NIVEIS) * maior) + 1;
      const ate = Math.floor((n / NIVEIS) * maior);
      if (ate < de) continue;
      const item = el('span', 'mc-leg');
      item.append(el('i', `mc-chave mc-n${n}`), el('small', '', de === ate ? num(de) : `${num(de)}–${num(ate)}`));
      legenda.append(item);
    }
    legenda.append(el('span', '', 'Mais'));

    const uteis = dados.mapa_calor.filter((c) => c.dia_semana >= 1 && c.dia_semana <= 5 && c.hora >= 8 && c.hora < 18)
      .reduce((s, c) => s + c.perguntas, 0);
    $('calor-sub').textContent = `${plural(total, 'pergunta', 'perguntas')} · mais movimentado: ${pico.nome.toLowerCase()} às ${pico.hora}h (${num(pico.perguntas)}) · ${pct(uteis / total)} em dia útil das 8h às 18h. Passe o mouse para ver o custo.`;
  }

  function mostrarDica(alvo) {
    const dica = $('dica-calor');
    if (!alvo || !alvo.dataset.dica) { dica.hidden = true; return; }
    const x = JSON.parse(alvo.dataset.dica);
    dica.innerHTML = '';
    dica.append(el('strong', '', `${x.nome}, ${x.h}h às ${x.h + 1}h`), el('span', 'dica-valor', plural(x.v, 'pergunta', 'perguntas')),
      el('span', 'discreto', `${dolar(x.custo)} · ${dolar3(x.custo / x.v)} por pergunta`));
    dica.hidden = false;
    const caixa = $('sec-calor').getBoundingClientRect();
    const r = alvo.getBoundingClientRect();
    const largura = dica.offsetWidth;
    dica.style.left = `${Math.max(8, Math.min(caixa.width - largura - 8, r.left - caixa.left + r.width / 2 - largura / 2))}px`;
    dica.style.top = `${Math.max(4, r.top - caixa.top - dica.offsetHeight - 6)}px`;
  }

  // --- 2. perguntas mais repetidas ---
  function avisoRepetidas(texto) {
    const p = $('repetidas-aviso');
    p.textContent = texto;
    p.hidden = !texto;
  }

  async function virarPedido(g, botao) {
    botao.disabled = true;
    try {
      const r = await U.api(`/api/uso/analise/pedido?${parametros()}`, { membros: g.membros });
      g.pedido_id = r.pedido.id;
      U.irParaPedido(r.pedido);
      desenharRepetidas();
      avisoRepetidas(r.novo
        ? `Pedido ${r.pedido.id} criado na fila (Gasto do mês → Pedidos e correções), tipo “Atalho / relatório fixo”, para decidir depois.`
        : `Essas perguntas já estavam no pedido ${r.pedido.id} da fila.`);
      const novo = document.querySelector(`[data-grupo="${CSS.escape(g.grupo)}"] .acao-fila`);
      if (novo) novo.focus();
    } catch (e) {
      botao.disabled = false;
      if (e.message !== 'sessão') avisoRepetidas(`Não deu para criar o pedido (${e.message}).`);
    }
  }

  function desenharRepetidas() {
    const lista = $('lista-repetidas');
    lista.innerHTML = '';
    if (!dados.repetidas.length) {
      lista.append(el('li', 'lista-vazia', 'Nenhuma pergunta se repetiu no mês (grupos com 2 ou mais perguntas parecidas).'));
      return;
    }
    dados.repetidas.forEach((g) => {
      const li = el('li', 'item repetida');
      li.dataset.grupo = g.grupo;
      const cab = el('div', 'item-cabeca');
      const titulo = el('div');
      const exemplo = g.exemplos[0];
      titulo.append(el('p', 'item-pergunta', `“${exemplo ? exemplo.pergunta : g.grupo}”`));
      const meta = el('p', 'item-meta');
      [`${num(g.vezes)} vezes`, plural(g.pessoas, 'pessoa', 'pessoas'), g.agentes.map((a) => dados.agentes[a] || a).join(', '),
        `${dolar(g.custo)} no total`, g.primeira.slice(0, 10) === g.ultima.slice(0, 10) ? quando(g.ultima) : `de ${quando(g.primeira)} a ${quando(g.ultima)}`]
        .forEach((t, i) => { if (i) meta.append(el('span', 'sep', '·')); meta.append(el('span', '', t)); });
      titulo.append(meta);
      const botoes = el('div', 'item-botoes');
      if (g.pedido_id) {
        botoes.append(selo(`Na fila: pedido ${g.pedido_id}`, 'info'));
        const b = el('button', 'botao pequeno acao-fila', 'Ver na fila');
        b.type = 'button';
        b.addEventListener('click', () => U.verFila());
        botoes.append(b);
      } else {
        const b = el('button', 'botao pequeno primario', 'Virar pedido');
        b.type = 'button';
        b.title = 'Cria um pedido “Atalho / relatório fixo” na fila com essas perguntas, para decidir depois (não chama a API do Claude)';
        b.addEventListener('click', () => virarPedido(g, b));
        botoes.append(b);
      }
      cab.append(titulo, botoes);
      li.append(cab);
      const barraVezes = el('div', 'repetida-barra');
      const maior = dados.repetidas[0].vezes;
      const b = el('div', 'barra');
      const s = el('span');
      s.style.width = `${Math.max(2, (g.vezes / maior) * 100)}%`;
      b.append(s);
      b.setAttribute('aria-hidden', 'true');
      barraVezes.append(b, el('span', 'repetida-chave', `Palavras do grupo: ${g.grupo}`));
      li.append(barraVezes);
      const det = el('details', 'item-resposta');
      det.append(el('summary', '', g.exemplos.length > 1 ? `Ver ${num(g.exemplos.length)} exemplos` : 'Ver o exemplo'));
      const ul = el('ul', 'pedido-perguntas');
      g.exemplos.forEach((x) => {
        const item = el('li');
        const abrir = el('button', 'link-pergunta', x.pergunta);
        abrir.type = 'button';
        abrir.title = 'Abrir a conversa';
        abrir.addEventListener('click', () => U.abrirTurno(x.id, abrir));
        item.append(abrir, el('p', 'item-meta', `${x.nome} · ${dados.agentes[x.agente] || x.agente} · ${quando(x.criado_em)}`));
        ul.append(item);
      });
      det.append(ul);
      li.append(det);
      lista.append(li);
    });
  }

  // --- 3. eficiência por agente / por modelo ---
  const COLUNAS = [
    { k: 'grupo', titulo: () => (por === 'agente' ? 'Agente' : 'Modelo'), texto: true },
    { k: 'respostas', titulo: () => 'Respostas', fmt: num },
    { k: 'custo_medio', titulo: () => 'Custo médio', fmt: dolar3, pior: 'max', dica: 'Custo médio por resposta' },
    { k: 'custo_mediano', titulo: () => 'Custo mediano', fmt: dolar3, pior: 'max', dica: 'Metade das respostas custou até isto' },
    { k: 'cache', titulo: () => 'Cache', fmt: pct, pior: 'min', dica: 'Tokens lidos do cache ÷ (entrada + gravados no cache + lidos do cache). Mais alto = mais barato' },
    { k: 'saida_media', titulo: () => 'Saída (tokens)', fmt: num, pior: 'max', dica: 'Média de tokens de saída por resposta' },
    { k: 'taxa_errada', titulo: () => 'Erradas', fmt: pct, pior: 'max', dica: 'Respostas marcadas como erradas ÷ respostas' },
    { k: 'taxa_erro', titulo: () => 'Com erro', fmt: pct, pior: 'max', dica: 'Turnos que terminaram com erro ÷ respostas' },
    { k: 'tempo_p50', titulo: () => 'Tempo p50', fmt: segundos, pior: 'max', dica: 'Metade das respostas chegou em até este tempo', tempo: true },
    { k: 'tempo_p95', titulo: () => 'Tempo p95', fmt: segundos, pior: 'max', dica: '95% das respostas chegaram em até este tempo', tempo: true },
  ];

  function piores(linhas) {
    const saida = {};
    if (linhas.length < 2) return saida;
    COLUNAS.filter((c) => c.pior).forEach((c) => {
      const comValor = linhas.filter((l) => l[c.k] !== null && l[c.k] !== undefined);
      if (comValor.length < 2) return;
      const valores = comValor.map((l) => l[c.k]);
      const alvo = c.pior === 'max' ? Math.max(...valores) : Math.min(...valores);
      if (Math.max(...valores) === Math.min(...valores)) return;  // todos iguais: ninguém é o pior
      saida[c.k] = comValor.find((l) => l[c.k] === alvo).grupo;
    });
    return saida;
  }

  function trocarPor(novo, foco) {
    por = novo;
    [['agente', 'seg-ef-agente'], ['modelo', 'seg-ef-modelo']].forEach(([nome, id]) => {
      const b = $(id);
      b.setAttribute('aria-selected', String(nome === por));
      b.tabIndex = nome === por ? 0 : -1;
      if (foco && nome === por) b.focus();
    });
    if (dados) desenharEficiencia();
  }

  function desenharEficiencia() {
    const tab = $('tab-eficiencia');
    tab.innerHTML = '';
    const linhas = dados.eficiencia[por].slice();
    const o = ordem[por];
    linhas.sort((a, b) => {
      const va = o.k === 'grupo' ? nomeGrupo(a.grupo) : a[o.k];
      const vb = o.k === 'grupo' ? nomeGrupo(b.grupo) : b[o.k];
      if (va === null || va === undefined) return 1;
      if (vb === null || vb === undefined) return -1;
      const r = typeof va === 'string' ? va.localeCompare(vb, 'pt-BR') : va - vb;
      return o.desc ? -r : r;
    });
    const thead = el('thead');
    const trh = el('tr');
    COLUNAS.forEach((c) => {
      const th = el('th', c.texto ? '' : 'num');
      th.scope = 'col';
      const b = el('button', 'ordenar', c.titulo());
      b.type = 'button';
      if (c.dica) b.title = c.dica;
      if (o.k === c.k) {
        th.setAttribute('aria-sort', o.desc ? 'descending' : 'ascending');
        const seta = el('span', 'seta-ordem', o.desc ? '▼' : '▲');
        seta.setAttribute('aria-hidden', 'true');
        b.append(seta);
      }
      b.addEventListener('click', () => {
        ordem[por] = { k: c.k, desc: o.k === c.k ? !o.desc : !c.texto };
        desenharEficiencia();
        const novo = [...$('tab-eficiencia').querySelectorAll('thead .ordenar')][COLUNAS.indexOf(c)];
        if (novo) novo.focus();
      });
      th.append(b);
      trh.append(th);
    });
    thead.append(trh);
    tab.append(thead);
    const tbody = el('tbody');
    if (!linhas.length) {
      U.vazio(tbody, COLUNAS.length, por === 'agente' ? 'Nenhuma resposta no mês.' : 'Nenhuma chamada à API no mês.');
      tab.append(tbody);
      $('eficiencia-nota').textContent = '';
      return;
    }
    const pior = piores(linhas);
    linhas.forEach((l) => {
      const tr = el('tr');
      COLUNAS.forEach((c) => {
        if (c.k === 'grupo') {
          const th = el('th', 'celula-titulo', nomeGrupo(l.grupo));
          th.scope = 'row';
          tr.append(th);
          return;
        }
        const v = l[c.k];
        const td = el('td', 'num');
        td.append(document.createTextNode(v === null || v === undefined ? '—' : c.fmt(v)));
        if (c.tempo && v !== null && v !== undefined && l.com_duracao < POUCOS) {
          td.classList.add('txt-apagado');
          td.title = `Só ${plural(l.com_duracao, 'resposta', 'respostas')} com tempo medido`;
        }
        if (pior[c.k] === l.grupo) {
          td.classList.add('celula-pior');
          td.prepend(selo('pior', 'aviso'), document.createTextNode(' '));
        }
        tr.append(td);
      });
      tbody.append(tr);
    });
    tab.append(tbody);
    if (Object.keys(pior).length) {
      const tfoot = el('tfoot');
      const tr = el('tr', 'linha-pior');
      COLUNAS.forEach((c) => {
        if (c.k === 'grupo') { const th = el('th', '', 'Pior em cada métrica'); th.scope = 'row'; tr.append(th); return; }
        tr.append(el('td', 'num', pior[c.k] ? nomeGrupo(pior[c.k]) : ''));
      });
      tfoot.append(tr);
      tab.append(tfoot);
    }
    const du = dados.duracao;
    const partes = [];
    if (!du.medido_desde) partes.push('O tempo de resposta começou a ser medido nesta versão do painel: as respostas antigas não têm tempo e ficam fora do p50/p95.');
    else if (du.sem_duracao) partes.push(`Tempo de resposta medido desde ${quando(du.medido_desde)}: ${plural(du.sem_duracao, 'resposta mais antiga', 'respostas mais antigas')} do mês, sem o tempo, ${du.sem_duracao === 1 ? 'fica' : 'ficam'} fora do p50/p95.`);
    if (linhas.some((l) => l.com_duracao && l.com_duracao < POUCOS)) partes.push(`Tempo em cinza: menos de ${POUCOS} respostas medidas, o p95 ainda é quase a mais lenta.`);
    partes.push(dados.scripts ? 'Inclui os scripts.' : 'Sem os scripts (comparação de modelos): marque acima para incluir.');
    $('eficiencia-nota').textContent = partes.join(' ');
  }

  // --- eventos ---
  document.addEventListener('uso:aba', (e) => {
    visivel = e.detail === 'analise';
    if (visivel) { gravarEndereco(); if (pendente) carregar(); }
  });
  document.addEventListener('uso:mes', (e) => {
    // a aba abriu já carregando este mês agora há pouco: não busca de novo
    if (dados && dados.mes === e.detail.dados.mes && Date.now() - carregadoEm < 5000) return;
    pendente = true;
    if (visivel) carregar();
  });
  $('analise-scripts').addEventListener('change', () => {
    scripts = $('analise-scripts').checked;
    carregar();
  });
  const segs = [$('seg-ef-agente'), $('seg-ef-modelo')];
  segs.forEach((b, i) => {
    b.addEventListener('click', () => trocarPor(i ? 'modelo' : 'agente'));
    b.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
      e.preventDefault();
      trocarPor(i ? 'agente' : 'modelo', true);
    });
  });
  const mapa = $('mapa-calor');
  mapa.addEventListener('mouseover', (e) => mostrarDica(e.target.closest('.mc-cel')));
  mapa.addEventListener('mouseleave', () => mostrarDica(null));
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') mostrarDica(null); });
})();
