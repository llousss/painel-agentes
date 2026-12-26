// Tela Uso e custos, aba "Gasto do mês" (só admin). Ordem de leitura pensada para bater o olho:
// 1) o crédito do mês e se vai faltar; 2) o que precisa de atenção; 3) de onde vem o gasto (dia, agente, pessoa);
// 4) qualidade das respostas: erradas (com "conferida") e a fila de pedidos das consultas que faltaram (triagem,
//    texto para o Claude Code, testar de novo, liberar agente); 5) consultas ao ERP e perguntas do mês.
// O mês escolhido (‹ ›), os filtros das perguntas e a busca ficam no endereço (estado-url.js). Qualquer pergunta
// abre numa gaveta com a conversa inteira, as consultas feitas, tokens e custo.
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const csrf = document.querySelector('meta[name="csrf"]').content;
  const MESES = ['janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho', 'agosto', 'setembro',
    'outubro', 'novembro', 'dezembro'];
  const LENTA_MS = 5000;      // consulta com média acima disso aparece como lenta
  const PERTO = 0.8;          // 80% do limite/crédito = perto
  const PASSO_RECENTES = 15;

  let d = null;               // última resposta de /api/uso
  let carregadoEm = 0;
  let abaQualidade = 'erradas';
  let verConferidas = false;
  const inicial = window.EstadoUrl.ler('uso');
  const mesInicial = inicial.get('mes') || window.EstadoUrl.ler('analise').get('mes') || '';  // link para a aba Análise
  let mes = /^\d{4}-\d{2}$/.test(mesInicial) ? mesInicial : '';  // '' = mês atual
  const filtro = { pessoa: inicial.get('pessoa') || '', agente: inicial.get('agente') || '',
    base: inicial.get('base') || '', q: (inicial.get('q') || '').slice(0, 200) };
  let perguntas = [];          // perguntas do mês já carregadas (em páginas)
  let totalPerguntas = 0;
  let geracaoPerg = 0;         // descarta a resposta de uma busca que já foi trocada por outra
  let geracaoUso = 0;          // idem para /api/uso (‹ › clicados rápido)
  const testando = new Map();  // pedido id -> passo do "Testar de novo" em andamento
  const textos = new Map();    // pedido id -> texto copiado para o Claude Code (para ver de novo)

  const SITUACOES = [['novo', 'Novo'], ['andamento', 'Em andamento'], ['aguardando', 'Aguardando banco ou publicação'],
    ['resolvido', 'Resolvido'], ['descartado', 'Descartado']];
  const NIVEL_SITUACAO = { novo: 'info', andamento: 'admin', aguardando: 'aviso', resolvido: 'ok', descartado: 'inativo' };
  const TIPOS = [['', 'Não classificado'], ['consulta_nova', 'Consulta nova'], ['ajuste', 'Ajuste numa consulta'],
    ['acesso', 'Acesso a outro agente'], ['sem_dado', 'Dado que não existe no ERP'], ['atalho', 'Atalho / relatório fixo'],
    ['correcao', 'Correção de resposta errada']];
  const ENCERRADAS = ['resolvido', 'descartado'];
  const nomeSituacao = (x) => (SITUACOES.find(([k]) => k === x) || [x, x])[1];
  const aberto = (p) => !ENCERRADAS.includes(p.situacao);

  // --- formatação ---
  const dolar = (v) => 'US$ ' + Number(v || 0).toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const num = (v) => Number(v || 0).toLocaleString('pt-BR');
  const pct = (f) => (f > 0 && f < 0.01 ? '< 1%' : `${Math.round(f * 100).toLocaleString('pt-BR')}%`);
  const ddmm = (iso) => `${iso.slice(8, 10)}/${iso.slice(5, 7)}`;
  const segundos = (ms) => (ms < 100 ? '< 0,1 s' : `${(ms / 1000).toLocaleString('pt-BR', { maximumFractionDigits: 1, minimumFractionDigits: ms < 10000 ? 1 : 0 })} s`);
  const plural = (n, um, varios) => `${num(n)} ${n === 1 ? um : varios}`;
  const nomeConsulta = (f) => ((d && d.rotulos) || {})[f] || f;
  const nomeAgente = (a) => ((d && d.agentes) || {})[a] || a;

  const nomeMes = (m, ano = true) => `${MESES[Number(m.slice(5, 7)) - 1][0].toUpperCase()}${MESES[Number(m.slice(5, 7)) - 1].slice(1)}${ano ? ` de ${m.slice(0, 4)}` : ''}`;
  function somarMes(m, delta) {
    const t = new Date(Number(m.slice(0, 4)), Number(m.slice(5, 7)) - 1 + delta, 1);
    return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}`;
  }
  function hojeIso() { return (d ? d.agora : registroAgora()).slice(0, 10); }
  function ontemIso() {
    const t = new Date(`${hojeIso()}T12:00:00`);
    t.setDate(t.getDate() - 1);
    return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-${String(t.getDate()).padStart(2, '0')}`;
  }
  function quando(t) {
    if (!t) return '—';
    const dia = t.slice(0, 10);
    const hora = t.slice(11, 16);
    if (dia === hojeIso()) return `hoje ${hora}`;
    if (dia === ontemIso()) return `ontem ${hora}`;
    return `${ddmm(t)} ${hora}`;
  }

  function el(tag, classe, texto) {
    const e = document.createElement(tag);
    if (classe) e.className = classe;
    if (texto !== undefined && texto !== null) e.textContent = texto;
    return e;
  }
  function barra(fracao, nivel) {
    const b = el('div', `barra${nivel ? ` ${nivel}` : ''}`);
    const s = el('span');
    s.style.width = `${Math.max(fracao > 0 ? 2 : 0, Math.min(100, fracao * 100))}%`;
    b.appendChild(s);
    return b;
  }
  function selo(texto, nivel) { return el('span', `selo selo-${nivel}`, texto); }

  // anexos de uma resposta errada (prints, PDF, planilhas): imagem em miniatura, o resto como link
  const EXT_IMAGEM = /\.(png|jpe?g|gif|webp)$/i;
  function tamanhoArquivo(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} MB`;
  }
  function anexosErrada(lista) {
    const caixa = el('div', 'anexos-admin');
    caixa.append(el('span', 'rotulo-campo', lista.length === 1 ? 'Anexo' : `${num(lista.length)} anexos`));
    const itens = el('div', 'anexos-admin-itens');
    lista.forEach((a) => {
      const link = el('a', EXT_IMAGEM.test(a.nome) ? 'anexo-miniatura' : 'anexo-arquivo');
      link.href = `/api/anexos/${encodeURIComponent(a.id)}`;
      link.target = '_blank';
      link.rel = 'noopener';
      link.title = `${a.nome} · ${tamanhoArquivo(a.tamanho)}`;
      if (EXT_IMAGEM.test(a.nome)) {
        const img = el('img');
        img.src = link.href;
        img.alt = a.nome;
        img.loading = 'lazy';
        link.append(img);
      } else {
        link.append(el('span', '', a.nome), el('span', 'discreto', tamanhoArquivo(a.tamanho)));
      }
      if (window.PreviaPlanilha?.tem(a.nome)) {
        // planilha: o clique abre a prévia; o link continua servindo para abrir em outra aba/baixar
        const grupo = el('span', 'anexo-com-previa');
        const ver = el('button', 'botao fantasma pequeno', 'Prévia');
        ver.type = 'button';
        ver.title = `Ver ${a.nome} sem baixar`;
        ver.addEventListener('click', () => window.PreviaPlanilha.abrir(a));
        grupo.append(link, ver);
        itens.append(grupo);
        return;
      }
      itens.append(link);
    });
    caixa.append(itens);
    return caixa;
  }
  function vazio(corpo, colunas, texto) {
    const tr = el('tr');
    const td = el('td', 'vazia', texto);
    td.colSpan = colunas;
    tr.appendChild(td);
    corpo.appendChild(tr);
  }

  // --- dados derivados ---
  function pessoas() { return d.por_usuario.filter((u) => !u.sistema); }
  function scripts() { return d.por_usuario.filter((u) => u.sistema); }
  function nivelLimite(f) { return f >= 1 ? 'perigo' : f >= PERTO ? 'aviso' : ''; }
  // limite do mês da pessoa: o próprio (cadastro) ou o padrão; meses passados usam o padrão de hoje
  function limiteDe(u) { return typeof u.limite === 'number' ? u.limite : d.limite_usuario; }
  function pendentes(lista) { return lista.filter((x) => !x.conferida_em); }

  // --- 1. crédito do mês ---
  function desenharOrcamento() {
    if (!d.mes_atual) { desenharOrcamentoFechado(); return; }
    $('legenda-previsao').hidden = false;
    $('passado-rotulo').textContent = 'Mês passado';
    $('sobra-rotulo').textContent = 'Ainda disponível';
    const { gasto_mes: gasto, credito_mensal: credito, previsao: p } = d;
    const fGasto = credito ? gasto / credito : 0;
    const fPrev = credito ? p.valor / credito : 0;
    const renova = ddmm(p.renova_em);

    $('orc-gasto').textContent = dolar(gasto);
    $('orc-de').textContent = `de ${dolar(credito)} · ${pct(fGasto)} usado`;

    let estado; let nivel; let frase;
    const ps = pessoas();
    if (gasto >= credito) {
      estado = 'Crédito esgotado'; nivel = 'perigo';
      frase = `O crédito acabou: nenhum agente responde até ${renova}, quando o mês vira.`;
    } else if (p.esgota_em) {
      estado = 'Vai faltar'; nivel = 'perigo';
      frase = `No ritmo atual, o crédito acaba por volta de ${ddmm(p.esgota_em)}. Daí até ${renova} os agentes não respondem.`;
    } else if (fPrev >= PERTO) {
      estado = 'Perto do limite'; nivel = 'aviso';
      frase = `No ritmo atual, o mês fecha em cerca de ${dolar(p.valor)} (${pct(fPrev)} do crédito). Renova em ${renova}.`;
    } else if (!ps.length) {
      estado = 'Sem uso'; nivel = 'neutro';
      frase = `Ninguém perguntou nada este mês ainda. O crédito renova em ${renova}.`;
    } else {
      estado = 'Dentro do previsto'; nivel = 'ok';
      frase = `No ritmo de uso das pessoas, o mês fecha em cerca de ${dolar(p.valor)} (${pct(fPrev)} do crédito). Renova em ${renova}.`;
    }
    const est = $('orc-estado');
    est.className = `estado estado-${nivel}`;
    est.textContent = estado;
    $('orc-frase').textContent = frase;

    const med = $('orc-medidor');
    med.className = `medidor medidor-${nivel}`;
    med.querySelector('.medidor-gasto').style.width = `${Math.min(100, fGasto * 100)}%`;
    med.querySelector('.medidor-previsao').style.width = `${Math.max(0, Math.min(100, fPrev * 100) - Math.min(100, fGasto * 100))}%`;
    med.setAttribute('aria-label', `Gasto ${pct(fGasto)} do crédito; previsão para o fim do mês ${pct(fPrev)}.`);

    $('prev-rotulo').textContent = `Previsão até ${ddmm(p.fim_mes)}`;
    $('prev-valor').textContent = dolar(p.valor);
    $('prev-sub').textContent = p.ritmo_dia > 0
      ? `${dolar(p.ritmo_dia)} por dia (média de ${plural(p.dias_base, 'dia', 'dias')})`
      : 'sem uso das pessoas para medir o ritmo';
    $('sobra-valor').textContent = dolar(Math.max(0, credito - gasto));
    $('sobra-sub').textContent = `renova em ${renova}, daqui a ${plural(p.dias_restantes + 1, 'dia', 'dias')}`;

    const pergPessoas = ps.reduce((s, u) => s + u.perguntas, 0);
    const gastoPessoas = ps.reduce((s, u) => s + u.custo, 0);
    const pergScripts = scripts().reduce((s, u) => s + u.perguntas, 0);
    $('perg-valor').textContent = num(pergPessoas);
    $('perg-sub').textContent = pergPessoas
      ? `${dolar(gastoPessoas / pergPessoas)} em média · ${plural(ps.length, 'pessoa', 'pessoas')}${pergScripts ? ` · +${num(pergScripts)} de scripts` : ''}`
      : (pergScripts ? `só ${num(pergScripts)} de scripts` : 'nenhuma ainda');
    $('passado-valor').textContent = d.mes_passado > 0 ? dolar(d.mes_passado) : '—';
    $('passado-sub').textContent = d.mes_passado > 0 ? (credito > 0 ? `${pct(d.mes_passado / credito)} do crédito` : '') : 'sem uso registrado';
  }

  // mês que já acabou: o que foi gasto, sem previsão (o crédito mostrado é o de hoje, do .env)
  function desenharOrcamentoFechado() {
    const { gasto_mes: gasto, credito_mensal: credito } = d;
    const fGasto = credito ? gasto / credito : 0;
    const ps = pessoas();
    $('orc-gasto').textContent = dolar(gasto);
    $('orc-de').textContent = `de ${dolar(credito)} · ${pct(fGasto)} usado`;
    const est = $('orc-estado');
    est.className = 'estado estado-neutro';
    est.textContent = 'Mês fechado';
    $('orc-frase').textContent = gasto > 0
      ? `${nomeMes(d.mes)} fechou em ${dolar(gasto)} (${pct(fGasto)} do crédito de hoje, ${dolar(credito)}).`
      : `Nenhum gasto em ${nomeMes(d.mes)}.`;
    const med = $('orc-medidor');
    med.className = `medidor medidor-${fGasto >= 1 ? 'perigo' : 'neutro'}`;
    med.querySelector('.medidor-gasto').style.width = `${Math.min(100, fGasto * 100)}%`;
    med.querySelector('.medidor-previsao').style.width = '0%';
    med.setAttribute('aria-label', `Gasto ${pct(fGasto)} do crédito.`);
    $('legenda-previsao').hidden = true;
    const dias = new Date(Number(d.mes.slice(0, 4)), Number(d.mes.slice(5, 7)), 0).getDate();
    const diasComUso = new Set(d.por_dia.map((l) => l.dia)).size;
    $('prev-rotulo').textContent = 'Média por dia';
    $('prev-valor').textContent = dolar(gasto / dias);
    $('prev-sub').textContent = diasComUso ? `${plural(diasComUso, 'dia', 'dias')} com uso em ${dias}` : 'sem uso no mês';
    $('sobra-rotulo').textContent = 'Sobrou do crédito';
    $('sobra-valor').textContent = dolar(Math.max(0, credito - gasto));
    $('sobra-sub').textContent = 'contando o crédito de hoje';
    const pergPessoas = ps.reduce((s, u) => s + u.perguntas, 0);
    const gastoPessoas = ps.reduce((s, u) => s + u.custo, 0);
    $('perg-valor').textContent = num(pergPessoas);
    $('perg-sub').textContent = pergPessoas ? `${dolar(gastoPessoas / pergPessoas)} em média · ${plural(ps.length, 'pessoa', 'pessoas')}` : 'nenhuma';
    $('passado-rotulo').textContent = nomeMes(somarMes(d.mes, -1), false);
    $('passado-valor').textContent = d.mes_passado > 0 ? dolar(d.mes_passado) : '—';
    $('passado-sub').textContent = d.mes_passado > 0 ? 'o mês antes deste' : 'sem uso registrado';
  }

  // --- 1b. comparação com o mês anterior ---
  function desenharComparacao() {
    const c = d.comparacao;
    const ant = somarMes(d.mes, -1);
    $('comparacao-sub').textContent = c.anterior_inteiro
      ? `${nomeMes(d.mes)} contra ${nomeMes(ant).toLowerCase()} inteiro.`
      : `Do dia 1 até agora, contra o mesmo período de ${nomeMes(ant, false).toLowerCase()} (até ${ddmm(c.anterior_ate)} às ${c.anterior_ate.slice(11, 16)}), para o mês pela metade não parecer menor.`;
    const itens = [
      ['Gasto', c.atual.gasto, c.anterior.gasto, dolar, 'com os scripts'],
      ['Perguntas', c.atual.perguntas, c.anterior.perguntas, num, 'das pessoas'],
      ['Pessoas que usaram', c.atual.pessoas, c.anterior.pessoas, num, ''],
      ['Respostas marcadas como erradas', c.atual.erradas, c.anterior.erradas, num, '', true],
    ];
    const dl = $('comparacao');
    dl.innerHTML = '';
    itens.forEach(([rotulo, agora, antes, fmt, nota, menosEhMelhor]) => {
      const caixa = el('div', 'comp-item');
      const dd = el('dd', 'comp-valor', fmt(agora));
      const dif = agora - antes;
      let variacao;
      if (!antes && !agora) variacao = el('span', 'comp-var neutra', 'sem uso nos dois');
      else if (!antes) variacao = el('span', 'comp-var neutra', 'antes não tinha');
      else {
        const f = dif / antes;
        const subiu = dif > 0;
        const igual = Math.abs(f) < 0.005;
        const bom = igual || !menosEhMelhor ? null : !subiu;
        variacao = el('span', `comp-var${igual ? ' neutra' : bom === true ? ' boa' : bom === false ? ' ruim' : ''}`);
        const seta = el('span', 'comp-seta', igual ? '=' : subiu ? '▲' : '▼');
        seta.setAttribute('aria-hidden', 'true');
        variacao.append(seta, document.createTextNode(igual ? ' igual' : ` ${subiu ? '+' : '−'}${pct(Math.abs(f))} (${subiu ? '+' : '−'}${fmt(Math.abs(dif))})`));
        if (!igual) variacao.append(el('span', 'visualmente-oculto', subiu ? ' a mais' : ' a menos'));
      }
      caixa.append(el('dt', '', rotulo), dd, variacao, el('small', '', `antes: ${fmt(antes)}${nota ? ` · ${nota}` : ''}`));
      dl.appendChild(caixa);
    });
  }

  // --- 2. precisa de atenção ---
  function irPara(secao, depois) {
    if (depois) depois();
    const alvo = $(secao);
    alvo.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start' });
    alvo.classList.remove('destacar');
    void alvo.offsetWidth; // reinicia a animação
    alvo.classList.add('destacar');
  }

  function desenharAtencao() {
    const itens = [];
    const { previsao: p, gasto_mes: gasto, credito_mensal: credito } = d;
    const atual = d.mes_atual;  // crédito e limites só fazem sentido no mês que está correndo
    if (!atual) {
      // mês fechado: sem aviso de crédito
    } else if (gasto >= credito) {
      itens.push({ nivel: 'perigo', texto: `Crédito do mês esgotado. Os agentes só voltam a responder em ${ddmm(p.renova_em)}.`, acao: 'Ver gasto', secao: 'sec-dias' });
    } else if (p.esgota_em) {
      itens.push({ nivel: 'perigo', texto: `No ritmo atual o crédito acaba por volta de ${ddmm(p.esgota_em)}.`, acao: 'Ver gasto', secao: 'sec-dias' });
    } else if (credito && p.valor / credito >= PERTO) {
      itens.push({ nivel: 'aviso', texto: `A previsão do mês está em ${pct(p.valor / credito)} do crédito.`, acao: 'Ver gasto', secao: 'sec-dias' });
    }
    (atual ? pessoas() : []).forEach((u) => {
      const lim = limiteDe(u);
      const f = lim > 0 ? u.custo / lim : 1; // limite 0 = bloqueado
      if (f >= 1) itens.push({ nivel: 'perigo', texto: `${u.nome} atingiu o limite de ${dolar(lim)} e não consegue mais perguntar este mês.`, acao: 'Ver pessoas', secao: 'sec-pessoas' });
      else if (f >= PERTO) itens.push({ nivel: 'aviso', texto: `${u.nome} já usou ${pct(f)} do limite do mês.`, acao: 'Ver pessoas', secao: 'sec-pessoas' });
    });
    d.consultas.filter((c) => c.erros > 0).forEach((c) => {
      itens.push({ nivel: atual ? 'perigo' : 'aviso', texto: `“${nomeConsulta(c.ferramenta)}” falhou ${plural(c.erros, 'vez', 'vezes')} em ${num(c.vezes)}${atual ? '' : ` em ${nomeMes(d.mes, false).toLowerCase()}`}.`, acao: 'Ver consultas', secao: 'sec-consultas' });
    });
    const erradas = pendentes(d.erradas).length;
    if (erradas) {
      itens.push({ nivel: 'aviso', texto: `${erradas === 1 ? '1 resposta marcada' : `${num(erradas)} respostas marcadas`} como errada para conferir.`, acao: 'Conferir', secao: 'sec-qualidade', depois: () => trocarQualidade('erradas') });
    }
    d.consultas.filter((c) => c.erros === 0 && c.ms_medio >= LENTA_MS).forEach((c) => {
      itens.push({ nivel: 'aviso', texto: `“${nomeConsulta(c.ferramenta)}” está lenta: ${segundos(c.ms_medio)} em média.`, acao: 'Ver consultas', secao: 'sec-consultas' });
    });
    d.consultas.filter((c) => c.lenta_semana && c.ms_medio < LENTA_MS).forEach((c) => {
      itens.push({ nivel: 'aviso', texto: `“${nomeConsulta(c.ferramenta)}” ficou mais lenta nos últimos 7 dias: ${segundos(c.ms_semana)} contra ${segundos(c.ms_medio)} no mês.`, acao: 'Ver consultas', secao: 'sec-consultas' });
    });
    const novos = d.pedidos.filter((p) => p.situacao === 'novo').length;
    if (novos) {
      itens.push({ nivel: 'info', texto: `${novos === 1 ? '1 pedido novo' : `${num(novos)} pedidos novos`} na fila para classificar.`, acao: 'Ver', secao: 'sec-qualidade', depois: () => trocarQualidade('sugestoes') });
    }

    const lista = $('lista-atencao');
    lista.innerHTML = '';
    const contador = $('atencao-contador');
    const urgentes = itens.filter((i) => i.nivel !== 'info').length;
    contador.hidden = !urgentes;
    contador.textContent = num(urgentes);
    contador.classList.toggle('contador-aviso', !itens.some((i) => i.nivel === 'perigo'));
    if (!itens.length) {
      const li = el('li', 'atencao-vazia');
      li.append(el('span', 'icone-ok', '✓'), el('span', '', atual
        ? 'Tudo em ordem: gasto dentro do previsto, consultas sem falha e nada para conferir.'
        : `Nada para conferir. Crédito e limites são avisados só no mês atual; aqui é ${nomeMes(d.mes, false).toLowerCase()}.`));
      li.firstChild.setAttribute('aria-hidden', 'true');
      lista.appendChild(li);
      return;
    }
    const rotulo = { perigo: 'Urgente', aviso: 'Atenção', info: 'Para ver' };
    const ordem = { perigo: 0, aviso: 1, info: 2 };
    itens.sort((a, b) => ordem[a.nivel] - ordem[b.nivel]).forEach((i) => {
      const li = el('li', `item-atencao nivel-${i.nivel}`);
      const marca = el('span', 'marca-nivel');
      marca.setAttribute('aria-hidden', 'true');
      const texto = el('p');
      texto.append(el('span', 'visualmente-oculto', `${rotulo[i.nivel]}: `), document.createTextNode(i.texto));
      const botao = el('button', 'botao pequeno', i.acao);
      botao.type = 'button';
      botao.addEventListener('click', () => irPara(i.secao, i.depois));
      li.append(marca, texto, botao);
      lista.appendChild(li);
    });
  }

  // --- 3a. gasto por dia ---
  function escalaBonita(max) {
    if (max <= 0) return 0.1;
    const pot = 10 ** Math.floor(Math.log10(max));
    return [1, 2, 2.5, 5, 10].map((m) => m * pot).find((v) => v >= max);
  }

  function desenharDias() {
    const hoje = hojeIso();
    const ano = Number(d.mes.slice(0, 4));
    const numMes = Number(d.mes.slice(5, 7));
    const diasNoMes = new Date(ano, numMes, 0).getDate();
    const porDia = {};
    d.por_dia.forEach((l) => {
      const x = porDia[l.dia] || (porDia[l.dia] = { pessoas: 0, scripts: 0, perguntas: 0, pergScripts: 0 });
      if (isSistema(l.login)) { x.scripts += l.custo; x.pergScripts += l.perguntas; } else { x.pessoas += l.custo; x.perguntas += l.perguntas; }
    });
    const totais = Object.values(porDia).map((x) => x.pessoas + x.scripts);
    const topo = escalaBonita(Math.max(0, ...totais));
    const temScripts = Object.values(porDia).some((x) => x.scripts > 0);
    document.querySelector('#sec-dias .legenda').hidden = !temScripts;
    const diasComUso = Object.keys(porDia).length;
    const maior = Object.entries(porDia).sort((a, b) => (b[1].pessoas + b[1].scripts) - (a[1].pessoas + a[1].scripts))[0];
    $('dias-sub').textContent = diasComUso
      ? `${nomeMes(d.mes, false)} · ${plural(diasComUso, 'dia', 'dias')} com uso · maior gasto em ${ddmm(maior[0])} (${dolar(maior[1].pessoas + maior[1].scripts)})`
      : (d.mes_atual ? 'Nenhum gasto este mês ainda.' : 'Nenhum gasto neste mês.');

    const g = $('grafico-dias');
    g.innerHTML = '';
    const eixo = el('div', 'gd-eixo');
    const area = el('div', 'gd-area');
    [1, 0.5, 0].forEach((f) => {
      const y = el('span', 'gd-y', dolar(topo * f));
      y.style.bottom = `${f * 100}%`;
      eixo.appendChild(y);
      const linha = el('span', `gd-grade${f === 0 ? ' base' : ''}`);
      linha.style.bottom = `${f * 100}%`;
      area.appendChild(linha);
    });
    const colunas = el('ol', 'gd-colunas');
    colunas.setAttribute('aria-label', 'Gasto por dia do mês');
    const rotulosX = el('div', 'gd-x');
    rotulosX.setAttribute('aria-hidden', 'true');
    for (let dia = 1; dia <= diasNoMes; dia += 1) {
      const iso = `${d.mes}-${String(dia).padStart(2, '0')}`;
      const x = porDia[iso];
      const futuro = iso > hoje;
      const li = el('li', `gd-col${futuro ? ' futuro' : ''}${iso === hoje ? ' hoje' : ''}`);
      const total = x ? x.pessoas + x.scripts : 0;
      if (!futuro) {
        li.tabIndex = 0;
        const partes = [`${ddmm(iso)}${iso === hoje ? ' (hoje)' : ''}: ${dolar(total)}`];
        if (x) {
          partes.push(plural(x.perguntas, 'pergunta', 'perguntas'));
          if (x.scripts > 0) partes.push(`${dolar(x.scripts)} de scripts`);
        }
        li.setAttribute('aria-label', partes.join(', '));
        li.dataset.dica = JSON.stringify({ iso, total, ...(x || {}) });
      }
      const pilha = el('span', 'gd-pilha');
      pilha.style.height = `${topo ? (total / topo) * 100 : 0}%`;
      if (x && x.pessoas > 0) { const s = el('span', 'seg seg-pessoas'); s.style.flexGrow = x.pessoas; pilha.appendChild(s); }
      if (x && x.scripts > 0) { const s = el('span', 'seg seg-scripts'); s.style.flexGrow = x.scripts; pilha.appendChild(s); }
      li.appendChild(pilha);
      colunas.appendChild(li);
      const rx = el('span', iso === hoje ? 'hoje' : '', (dia === 1 || dia % 5 === 0 || iso === hoje) ? String(dia) : '');
      rotulosX.appendChild(rx);
    }
    area.appendChild(colunas);
    g.append(eixo, area, el('span'), rotulosX);
  }
  function isSistema(login) { return d.por_usuario.some((u) => u.login === login && u.sistema); }

  function mostrarDica(alvo) {
    const dica = $('dica-grafico');
    if (!alvo || !alvo.dataset.dica) { dica.hidden = true; return; }
    const x = JSON.parse(alvo.dataset.dica);
    dica.innerHTML = '';
    dica.append(el('strong', '', `${ddmm(x.iso)}${x.iso === hojeIso() ? ' · hoje' : ''}`), el('span', 'dica-valor', dolar(x.total)));
    if (x.total > 0) {
      const ul = el('ul');
      ul.append(el('li', '', `Pessoas: ${dolar(x.pessoas)} · ${plural(x.perguntas, 'pergunta', 'perguntas')}`));
      if (x.scripts > 0) ul.append(el('li', '', `Scripts: ${dolar(x.scripts)} · ${plural(x.pergScripts, 'pergunta', 'perguntas')}`));
      dica.appendChild(ul);
    } else {
      dica.appendChild(el('span', 'discreto', 'Sem uso'));
    }
    dica.hidden = false;
    const caixa = $('sec-dias').getBoundingClientRect();
    const r = alvo.getBoundingClientRect();
    const largura = dica.offsetWidth;
    let esquerda = r.left - caixa.left + r.width / 2 - largura / 2;
    esquerda = Math.max(8, Math.min(caixa.width - largura - 8, esquerda));
    dica.style.left = `${esquerda}px`;
    // em cima da barra (ou da base, se o dia não teve gasto), sem passar do topo do bloco
    const pilha = alvo.querySelector('.gd-pilha').getBoundingClientRect();
    const topoBarra = pilha.height ? pilha.top : r.bottom;
    dica.style.top = `${Math.max(4, topoBarra - caixa.top - dica.offsetHeight - 4)}px`;
  }

  // --- 3b. por agente ---
  function desenharAgentes() {
    const lista = $('lista-agentes');
    lista.innerHTML = '';
    const total = d.por_agente.reduce((s, a) => s + a.custo, 0);
    if (!d.por_agente.length) { lista.appendChild(el('li', 'discreto pequeno-texto', 'Nenhum uso no mês.')); return; }
    d.por_agente.forEach((a) => {
      const li = el('li');
      const linha = el('div', 'barra-h-linha');
      linha.append(el('span', 'barra-h-nome', nomeAgente(a.agente)), el('strong', 'num-tab', dolar(a.custo)));
      li.append(linha, barra(total ? a.custo / total : 0),
        el('span', 'barra-h-sub', `${pct(total ? a.custo / total : 0)} do gasto · ${plural(a.perguntas, 'pergunta', 'perguntas')}`));
      lista.appendChild(li);
    });
  }

  // --- 3c. por pessoa ---
  function desenharPessoas() {
    const corpo = document.querySelector('#tab-pessoas tbody');
    corpo.innerHTML = '';
    const ps = pessoas();
    const sc = scripts();
    $('pessoas-sub').textContent = `Cada pessoa pode gastar até ${dolar(d.limite_usuario)} por mês (ou o limite próprio, dado em Usuários). Ao chegar no limite, para de perguntar até o mês virar.`;
    if (!ps.length && !sc.length) { vazio(corpo, 4, 'Ninguém perguntou nada no mês.'); }
    ps.forEach((u) => {
      const lim = limiteDe(u);
      const f = lim > 0 ? u.custo / lim : 1; // limite 0 = bloqueado
      const nivel = nivelLimite(f);
      const tr = el('tr');
      const tdNome = el('td');
      tdNome.append(botaoFiltrarPessoa(u), el('span', 'celula-sub', `última pergunta ${quando(u.ultima)}`));
      const tdLim = el('td', 'col-limite');
      const linha = el('div', 'limite-linha');
      linha.append(barra(f, nivel));
      const txt = el('span', 'limite-texto', f >= 1 ? 'esgotado' : `${pct(f)} de ${dolar(lim)} · sobra ${dolar(lim - u.custo)}`);
      linha.append(txt);
      tdLim.append(linha);
      if (nivel) tdLim.append(selo(f >= 1 ? 'Limite atingido' : 'Perto do limite', nivel));
      tr.append(tdNome, el('td', 'num', num(u.perguntas)), el('td', 'num', dolar(u.custo)), tdLim);
      corpo.appendChild(tr);
    });
    if (sc.length) {
      const sep = el('tr', 'linha-grupo');
      const td = el('td', '', 'Scripts do TI · fora do limite por pessoa, mas contam no crédito');
      td.colSpan = 4;
      sep.appendChild(td);
      corpo.appendChild(sep);
      sc.forEach((u) => {
        const tr = el('tr', 'linha-script');
        const tdNome = el('td');
        tdNome.append(el('span', 'celula-titulo', u.nome), el('span', 'celula-sub', `última rodada ${quando(u.ultima)}`));
        tr.append(tdNome, el('td', 'num', num(u.perguntas)), el('td', 'num', dolar(u.custo)), el('td', 'col-limite discreto pequeno-texto', 'Sem limite'));
        corpo.appendChild(tr);
      });
    }
    const semUso = d.sem_uso || [];
    const nota = $('pessoas-sem-uso');
    if (nota) nota.remove();
    if (semUso.length) {
      const p = el('p', 'nota-rodape');
      p.id = 'pessoas-sem-uso';
      p.textContent = `Sem perguntas no mês: ${semUso.join(', ')}.`;
      $('sec-pessoas').appendChild(p);
    }
  }

  // --- 4. qualidade das respostas ---
  function trocarQualidade(aba, foco) {
    abaQualidade = aba;
    avisoQualidade('');
    verConferidas = false;
    [['erradas', 'seg-erradas'], ['sugestoes', 'seg-sugestoes']].forEach(([nome, id]) => {
      const b = $(id);
      b.setAttribute('aria-selected', String(nome === aba));
      b.tabIndex = nome === aba ? 0 : -1;
      if (foco && nome === aba) b.focus();
    });
    desenharQualidade();
  }

  async function conferir(tipo, id, conferida, item, botao) {
    botao.disabled = true;
    try {
      const resp = await fetch(`/api/uso/${tipo}/${id}/conferida`, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
        body: JSON.stringify({ conferida }),
      });
      if (resp.status === 401) { window.location.href = '/login'; return; }
      if (!resp.ok) throw new Error(`Erro ${resp.status}`);
      item.conferida_em = conferida ? d.agora : null;
      desenharQualidade();
      desenharAtencao();
    } catch (e) {
      botao.disabled = false;
      const li = botao.closest('.item');
      let aviso = li.querySelector('.item-erro');
      if (!aviso) { aviso = el('p', 'login-erro item-erro'); aviso.setAttribute('role', 'alert'); li.appendChild(aviso); }
      aviso.textContent = `Não deu para marcar (${e.message}). Tente de novo.`;
    }
  }

  function desenharQualidade() {
    const erradas = abaQualidade === 'erradas';
    $('n-erradas').textContent = pendentes(d.erradas).length || '';
    $('n-sugestoes').textContent = d.pedidos.filter(aberto).length || '';
    $('qualidade-explica').textContent = erradas
      ? 'Respostas que as pessoas marcaram no botão “Resposta errada”. Veja o comentário, os anexos e a resposta; para corrigir, “Corrigir” manda a resposta para a fila de pedidos, com o texto para o Claude Code, o “Testar de novo” e o aviso para quem marcou.'
      : 'Perguntas que o agente não respondeu por falta de consulta (a mesma pergunta cai no mesmo pedido) e correções de respostas erradas. Classifique, resolva pelo atalho e teste de novo; ao marcar como resolvido, quem perguntou recebe um aviso no chat.';
    const lista = $('lista-qualidade');
    lista.innerHTML = '';
    const todos = erradas ? d.erradas : d.pedidos;
    const ehAberto = erradas ? (x) => !x.conferida_em : aberto;
    const pend = todos.filter(ehAberto);
    const conf = todos.filter((x) => !ehAberto(x));
    const mostrar = verConferidas ? pend.concat(conf) : pend;
    if (!mostrar.length) {
      lista.appendChild(el('li', 'lista-vazia', erradas
        ? (conf.length ? 'Nenhuma resposta errada para conferir. As já conferidas estão guardadas abaixo.' : 'Ninguém marcou resposta como errada.')
        : (conf.length ? 'Nenhum pedido aberto. Os resolvidos e descartados estão guardados abaixo.' : 'Nenhuma pergunta ficou sem consulta e nenhuma correção foi aberta.')));
    }
    mostrar.forEach((x) => lista.appendChild(erradas ? itemErrada(x) : itemPedido(x)));
    const b = $('mostrar-conferidas');
    b.hidden = !conf.length;
    b.textContent = erradas
      ? (verConferidas ? 'Esconder as conferidas' : `Mostrar ${plural(conf.length, 'conferida', 'conferidas')}`)
      : (verConferidas ? 'Esconder os encerrados' : `Mostrar ${plural(conf.length, 'encerrado', 'encerrados')} (resolvidos e descartados)`);
  }

  function botaoConferir(tipo, id, item) {
    const b = el('button', `botao pequeno${item.conferida_em ? ' fantasma' : ''}`, item.conferida_em ? 'Desfazer' : 'Marcar como conferida');
    b.type = 'button';
    b.addEventListener('click', () => conferir(tipo, id, !item.conferida_em, item, b));
    return b;
  }

  function textoResposta(texto) {
    const div = el('div', 'resposta-texto cartao');
    div.innerHTML = window.Markdown.html(texto || '(sem texto)');  // markdown.js escapa o HTML
    return div;
  }

  function meta(partes) {
    const p = el('p', 'item-meta');
    partes.filter(Boolean).forEach((t, i) => { if (i) p.append(el('span', 'sep', '·')); p.append(el('span', '', t)); });
    return p;
  }

  function itemErrada(x) {
    const li = el('li', `item${x.conferida_em ? ' conferido' : ''}`);
    const cab = el('div', 'item-cabeca');
    const titulo = el('div');
    titulo.append(el('p', 'item-pergunta', x.pergunta));
    titulo.append(meta([x.nome, nomeAgente(x.agente), `marcada ${quando(x.criado_em)}`, x.conferida_em ? `conferida ${quando(x.conferida_em)}` : '']));
    const botoes = el('div', 'item-botoes');
    const correcaoAberta = x.pedido_id && x.pedido_situacao && !ENCERRADAS.includes(x.pedido_situacao);
    if (correcaoAberta) {
      const b = el('button', 'botao pequeno primario', `Ver a correção (pedido ${x.pedido_id})`);
      b.type = 'button';
      b.addEventListener('click', () => irParaPedido(x.pedido_id));
      botoes.append(b);
    } else {
      const b = el('button', 'botao pequeno primario', x.pedido_id ? 'Corrigir de novo' : 'Corrigir');
      b.type = 'button';
      b.title = 'Abre um pedido de correção na fila: texto para o Claude Code com o comentário, os anexos e as consultas usadas, Testar de novo e aviso para quem marcou';
      b.addEventListener('click', () => corrigir(x, b));
      botoes.append(b);
    }
    botoes.append(botaoAbrir(x.turno_id, 'Abrir a conversa'));
    if (!correcaoAberta) botoes.append(botaoConferir('errada', x.turno_id, x));
    cab.append(titulo, botoes);
    if (x.pedido_id) {
      titulo.append(el('p', 'item-correcao', correcaoAberta
        ? `Em correção no pedido ${x.pedido_id} (${nomeSituacao(x.pedido_situacao).toLowerCase()}).`
        : x.pedido_situacao === 'resolvido' ? `Corrigida no pedido ${x.pedido_id}.` : `Correção descartada no pedido ${x.pedido_id}.`));
    }
    li.append(cab);
    if (x.comentario) {
      const q = el('blockquote', 'item-comentario');
      q.append(el('span', 'rotulo-campo', 'Comentário'), el('span', '', x.comentario));
      li.append(q);
    } else {
      li.append(el('p', 'item-sem-comentario', 'Sem comentário de quem marcou.'));
    }
    if (x.anexos && x.anexos.length) li.append(anexosErrada(x.anexos));
    const det = el('details', 'item-resposta');
    const consultas = [...new Set((x.consultas || []).map((c) => nomeConsulta(c.ferramenta)))];
    det.append(el('summary', '', `Ver a resposta do agente${consultas.length === 1 ? ' e a consulta usada' : consultas.length ? ` e as ${num(consultas.length)} consultas usadas` : ''}`));
    det.append(textoResposta(x.resposta));
    if (consultas.length) {
      const chips = el('div', 'chips');
      consultas.forEach((c) => chips.append(el('span', 'chip', c)));
      det.append(chips);
    }
    li.append(det);
    return li;
  }

  // abre (ou reabre) a correção da resposta errada e leva até o pedido na fila
  async function corrigir(x, botao) {
    botao.disabled = true;
    try {
      const r = await api(`/api/uso/errada/${x.turno_id}/corrigir`, {});
      x.pedido_id = r.pedido.id;
      x.pedido_situacao = r.pedido.situacao;
      x.conferida_em = x.conferida_em || d.agora;
      if (!d.pedidos.some((p) => p.id === r.pedido.id)) d.pedidos.unshift(r.pedido);
      else d.pedidos = d.pedidos.map((p) => (p.id === r.pedido.id ? r.pedido : p));
      desenharAtencao();
      irParaPedido(r.pedido.id, r.criado
        ? 'Correção aberta. Copie o pedido para o Claude Code; depois de publicar, teste de novo e marque como resolvido.'
        : 'Esta resposta já tem correção aberta.');
    } catch (e) {
      botao.disabled = false;
      const li = botao.closest('.item');
      if (e.message !== 'sessão') avisoNoItem(li, `Não deu para abrir a correção (${e.message}).`, 'erro');
    }
  }

  function irParaPedido(id, texto) {
    trocarQualidade('sugestoes');
    const li = document.querySelector(`[data-pedido="${id}"]`);
    if (!li) { avisoQualidade(`O pedido ${id} está em “Mostrar encerrados”.`); return; }
    li.scrollIntoView({ block: 'nearest' });
    if (texto) avisoNoItem(li, texto, 'ok');
    const alvo = li.querySelector('.acao-copiar') || li.querySelector('select');
    if (alvo) alvo.focus();
  }

  // --- 4b. fila de pedidos ---
  async function api(url, corpo) {
    const resp = await fetch(url, corpo === undefined ? { credentials: 'same-origin' } : {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify(corpo),
    });
    if (resp.status === 401) { window.location.href = '/login'; throw new Error('sessão'); }
    let dados = {};
    try { dados = await resp.json(); } catch (e) { /* sem JSON */ }
    if (!resp.ok) throw new Error(dados.erro || `Erro ${resp.status}`);
    return dados;
  }

  function avisoNoItem(li, texto, tipo) {
    let aviso = li.querySelector('.item-status');
    if (!aviso) { aviso = el('p', 'item-status'); aviso.setAttribute('role', 'status'); li.appendChild(aviso); }
    aviso.className = `item-status${tipo === 'erro' ? ' login-erro' : ' item-ok'}`;
    aviso.textContent = texto;
  }

  function trocarPedido(novo, sai) {
    const antes = d.pedidos.find((p) => p.id === novo.id);
    // o texto para o Claude Code leva tipo, agente e perguntas: depois de mudar, busca de novo
    [novo.id, sai].forEach((id) => { buscando.delete(id); textos.delete(`pronto-${id}`); });
    d.pedidos = d.pedidos.filter((p) => p.id !== sai).map((p) => (p.id === novo.id ? novo : p));
    d.erradas.forEach((x) => {  // a resposta errada mostra a situação da correção
      if (x.pedido_id === sai) x.pedido_id = novo.id;
      if (x.pedido_id === novo.id) x.pedido_situacao = novo.situacao;
    });
    desenharQualidade();
    desenharAtencao();
    // encerrado sai da lista de abertos: diz onde ele foi parar, em vez de sumir sem explicação
    if (antes && aberto(antes) && !aberto(novo) && !verConferidas) {
      avisoQualidade(`Pedido ${novo.id} ${novo.situacao === 'resolvido' ? `resolvido: quem ${novo.tipo === 'correcao' ? 'marcou a resposta' : 'perguntou'} vai ver o aviso no chat` : 'descartado'}. Ele fica em “Mostrar encerrados”.`);
    }
  }
  function avisoQualidade(texto) {
    const p = $('qualidade-aviso');
    p.textContent = texto;
    p.hidden = !texto;
  }

  // muda o pedido e redesenha; o foco volta para o mesmo controle do pedido
  async function alterar(p, li, corpo, foco) {
    li.querySelectorAll('button, select, input').forEach((c) => { c.disabled = true; });
    try {
      const r = await api(`/api/pedidos/${p.id}`, corpo);
      trocarPedido(r.pedido);
      const novoLi = document.querySelector(`[data-pedido="${p.id}"]`);
      const alvo = novoLi && foco && novoLi.querySelector(foco);
      if (alvo) alvo.focus();
      return r.pedido;
    } catch (e) {
      li.querySelectorAll('button, select, input').forEach((c) => { c.disabled = false; });
      if (e.message !== 'sessão') avisoNoItem(li, `Não deu para salvar (${e.message}). Tente de novo.`, 'erro');
      return null;
    }
  }

  async function copiarTexto(texto) {
    if (navigator.clipboard && window.isSecureContext) {
      try { await navigator.clipboard.writeText(texto); return true; } catch (e) { /* sem permissão: tenta pela seleção */ }
    }
    // HTTP sem cadeado (piloto na rede) não tem a API de área de transferência: copia pela seleção
    const t = el('textarea');
    t.value = texto;
    t.setAttribute('readonly', '');
    t.style.position = 'fixed'; t.style.opacity = '0';
    document.body.appendChild(t);
    t.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    t.remove();
    return ok;
  }

  // o navegador só deixa copiar logo depois do clique: o texto é buscado antes (mouse em cima ou foco no botão)
  const buscando = new Map();
  function buscarTexto(p) {
    if (!buscando.has(p.id)) {
      buscando.set(p.id, api(`/api/pedidos/${p.id}/texto`).then((r) => r.texto, (e) => { buscando.delete(p.id); throw e; }));
    }
    return buscando.get(p.id);
  }

  async function copiarPedido(p, li, botao) {
    botao.disabled = true;
    try {
      const pronto = textos.get(`pronto-${p.id}`);
      const copia = pronto ? copiarTexto(pronto) : null;  // síncrono no clique, quando o texto já veio
      const texto = pronto || await buscarTexto(p);
      textos.set(p.id, texto);
      const ok = copia ? await copia : await copiarTexto(texto);
      if (p.situacao === 'novo') await alterar(p, li, { situacao: 'andamento' }, '.acao-copiar');
      else desenharQualidade();
      const novoLi = document.querySelector(`[data-pedido="${p.id}"]`) || li;
      avisoNoItem(novoLi, ok ? 'Copiado. Cole numa sessão do Claude Code no painel-agentes.'
        : 'Não deu para copiar sozinho: abra “Ver o texto copiado” e copie (Ctrl+A, Ctrl+C).', ok ? 'ok' : 'erro');
      if (!ok) { const det = novoLi.querySelector('.pedido-texto'); if (det) det.open = true; }
    } catch (e) {
      botao.disabled = false;
      if (e.message !== 'sessão') avisoNoItem(li, `Não deu para montar o texto (${e.message}).`, 'erro');
    }
  }

  async function testar(p, li, botao) {
    botao.disabled = true;
    try {
      const r = await api(`/api/pedidos/${p.id}/testar`, {});
      testando.set(p.id, 'Na fila…');
      desenharQualidade();
      let t;
      for (;;) {
        await new Promise((ok) => setTimeout(ok, 1000));
        t = await api(`/api/turnos/${r.turno_id}`);
        if (t.status !== 'andando') break;
        testando.set(p.id, t.passo || 'Pensando…');
        const passo = document.querySelector(`[data-pedido="${p.id}"] .pedido-testando`);
        if (passo) passo.textContent = `Testando: ${testando.get(p.id)}`;
      }
      testando.delete(p.id);
      const atual = d.pedidos.find((x) => x.id === p.id);
      if (atual) atual.teste = { id: t.id, status: t.status, resposta: t.resposta, consultas: t.consultas, criado_em: registroAgora() };
      desenharQualidade();
    } catch (e) {
      testando.delete(p.id);
      desenharQualidade();
      const novoLi = document.querySelector(`[data-pedido="${p.id}"]`) || li;
      if (e.message !== 'sessão') avisoNoItem(novoLi, `Não deu para testar (${e.message}).`, 'erro');
    }
  }
  function registroAgora() {
    const t = new Date();
    const dd = (n) => String(n).padStart(2, '0');
    return `${t.getFullYear()}-${dd(t.getMonth() + 1)}-${dd(t.getDate())} ${dd(t.getHours())}:${dd(t.getMinutes())}:${dd(t.getSeconds())}`;
  }

  async function liberar(p, li, login, agente, botao) {
    botao.disabled = true;
    try {
      const r = await api(`/api/pedidos/${p.id}/liberar`, { login, agente });
      trocarPedido(r.pedido);
      const novoLi = document.querySelector(`[data-pedido="${p.id}"]`);
      if (novoLi) avisoNoItem(novoLi, r.pedido.situacao === 'resolvido'
        ? `${nomeAgente(agente)} liberado. Pedido resolvido: quem perguntou vai ver o aviso no chat.`
        : `${nomeAgente(agente)} liberado.`, 'ok');
    } catch (e) {
      botao.disabled = false;
      if (e.message !== 'sessão') avisoNoItem(li, `Não deu para liberar (${e.message}).`, 'erro');
    }
  }

  async function juntar(p, li, destino, botao) {
    botao.disabled = true;
    try {
      const r = await api(`/api/pedidos/${p.id}/juntar`, { destino });
      trocarPedido(r.pedido, p.id);
      const novoLi = document.querySelector(`[data-pedido="${destino}"]`);
      if (novoLi) { avisoNoItem(novoLi, 'Pedidos juntados.', 'ok'); novoLi.scrollIntoView({ block: 'nearest' }); }
    } catch (e) {
      botao.disabled = false;
      if (e.message !== 'sessão') avisoNoItem(li, `Não deu para juntar (${e.message}).`, 'erro');
    }
  }

  function campoSelect(rotulo, opcoes, valor, classe) {
    const label = el('label', `campo-pedido ${classe || ''}`);
    label.append(el('span', 'rotulo-campo', rotulo));
    const sel = el('select', 'campo-select');
    opcoes.forEach(([v, t]) => sel.add(new Option(t, v)));
    sel.value = valor;
    label.append(sel);
    return [label, sel];
  }

  function itemPedido(p) {
    const encerrado = !aberto(p);
    const li = el('li', `item pedido${encerrado ? ' conferido' : ''}`);
    li.dataset.pedido = p.id;
    const pessoas = p.perguntas.filter((s) => !s.sistema);
    const nomes = [...new Set(p.perguntas.map((s) => s.nome))];
    const ultima = p.perguntas.length ? p.perguntas[p.perguntas.length - 1] : null;
    const resposta = p.agente_resposta && p.agente_resposta !== p.agente ? ` → ${nomeAgente(p.agente_resposta)}` : '';

    // cabeça: a pergunta (o que a pessoa escreveu) e o que faltou
    const cab = el('div', 'item-cabeca');
    const titulo = el('div');
    titulo.append(el('p', 'item-pergunta', ultima ? `“${ultima.pergunta}”` : p.titulo));
    titulo.append(meta([`Pedido ${p.id}`, `${nomeAgente(p.agente)}${resposta}`,
      p.perguntas.length > 1 ? `perguntado ${num(p.perguntas.length)}× por ${nomes.join(', ')}` : nomes[0],
      ultima ? quando(ultima.criado_em) : '', encerrado && p.encerrado_em ? `${nomeSituacao(p.situacao).toLowerCase()} ${quando(p.encerrado_em)}` : '']));
    cab.append(titulo, selo(nomeSituacao(p.situacao), NIVEL_SITUACAO[p.situacao] || 'inativo'));
    li.append(cab);
    const q = el('blockquote', 'item-comentario info');
    const correcao = p.tipo === 'correcao';
    q.append(el('span', 'rotulo-campo', p.tipo === 'atalho' ? 'Por que entrou na fila (aba Análise)'
      : correcao ? `O que estava errado, segundo ${ultima ? ultima.nome : 'quem marcou'}` : 'O que faltou, segundo o agente'), el('span', '', p.titulo));
    li.append(q);
    const anexosPedido = p.perguntas.flatMap((s) => s.anexos || []);
    if (anexosPedido.length) li.append(anexosErrada(anexosPedido));

    // triagem
    const campos = el('div', 'pedido-campos');
    const [lSit, sSit] = campoSelect('Situação', SITUACOES, p.situacao, 'campo-situacao');
    sSit.addEventListener('change', () => alterar(p, li, { situacao: sSit.value }, '.campo-situacao select'));
    const [lTipo, sTipo] = campoSelect('Tipo', TIPOS, p.tipo || '', 'campo-tipo');
    sTipo.addEventListener('change', () => {
      const corpo = { tipo: sTipo.value };
      // acesso: grava já o agente que o campo "Agente que responde" vai mostrar (o Testar usa o mesmo)
      if (sTipo.value === 'acesso' && (!p.agente_resposta || p.agente_resposta === p.agente)) {
        const outro = Object.keys(d.agentes).find((a) => a !== p.agente);
        if (outro) corpo.agente_resposta = outro;
      }
      alterar(p, li, corpo, '.campo-tipo select');
    });
    const lNota = el('label', 'campo-pedido campo-nota');
    lNota.append(el('span', 'rotulo-campo', 'Anotação'));
    const nota = el('input', 'campo-texto');
    nota.type = 'text';
    nota.maxLength = 500;
    nota.value = p.nota || '';
    nota.placeholder = p.tipo === 'correcao'
      ? (p.situacao === 'descartado' ? 'Ex.: a resposta estava certa, o relatório era de outro período' : 'Ex.: filtro de venda cancelada corrigido em vendas_do_periodo')
      : p.situacao === 'descartado' ? 'Por que não vai ter consulta?' : 'Ex.: consulta nova em revisão';
    const salvarNota = () => { if (nota.value.trim() !== (p.nota || '')) alterar(p, li, { nota: nota.value }, '.campo-nota input'); };
    nota.addEventListener('change', salvarNota);
    nota.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); salvarNota(); } });
    lNota.append(nota);
    campos.append(lSit, lTipo, lNota);
    li.append(campos);

    // atalhos para resolver
    const acoes = el('div', 'item-acoes');
    if (p.tipo !== 'acesso' && p.tipo !== 'sem_dado') {
      const b = el('button', `botao pequeno acao-copiar${encerrado ? '' : ' primario'}`, 'Copiar pedido para o Claude Code');
      b.type = 'button';
      b.title = p.tipo === 'correcao'
        ? 'Copia a pergunta, a resposta errada, o comentário, os anexos (caminho no disco), as consultas com os parâmetros e como corrigir'
        : 'Copia as perguntas, a resposta do agente, as consultas que já existem e os padrões do projeto';
      const preparar = () => buscarTexto(p).then((t) => textos.set(`pronto-${p.id}`, t), () => {});
      b.addEventListener('pointerenter', preparar);
      b.addEventListener('focus', preparar);
      b.addEventListener('click', () => copiarPedido(p, li, b));
      acoes.append(b);
    }
    // agente que passa a responder: o "Testar" roda nele e o aviso leva quem perguntou até ele
    // (ex.: perguntaram no Vendas, mas a consulta nova é do Financeiro)
    if (p.tipo !== 'sem_dado') {
      const acesso = p.tipo === 'acesso';
      const candidatos = Object.keys(d.agentes).filter((a) => !acesso || a !== p.agente);
      const alvo = acesso ? (p.agente_resposta && p.agente_resposta !== p.agente ? p.agente_resposta : candidatos[0]) : (p.agente_resposta || '');
      const opcoes = (acesso ? [] : [['', 'O de cada pergunta']]).concat(candidatos.map((a) => [a, nomeAgente(a)]));
      const [lAg, sAg] = campoSelect('Agente que responde', opcoes, alvo, 'campo-agente');
      lAg.title = 'O “Testar” roda neste agente e o aviso leva quem perguntou até ele';
      sAg.addEventListener('change', () => alterar(p, li, { agente_resposta: sAg.value }, '.campo-agente select'));
      acoes.append(lAg);
      if (acesso) {
        const semAcesso = [...new Map(pessoas.filter((x) => x.no_cadastro && !(x.acesso || {})[alvo]).map((x) => [x.login, x])).values()];
        semAcesso.forEach((x) => {
          const b = el('button', 'botao pequeno primario', `Liberar ${nomeAgente(alvo)} para ${x.nome}`);
          b.type = 'button';
          b.addEventListener('click', () => liberar(p, li, x.login, alvo, b));
          acoes.append(b);
        });
        if (!semAcesso.length && alvo) acoes.append(el('span', 'pedido-dica', `Quem perguntou já usa o ${nomeAgente(alvo)}.`));
      }
    }
    if (p.tipo !== 'sem_dado' && p.perguntas.length) {
      const b = el('button', 'botao pequeno', testando.has(p.id) ? 'Testando…' : (p.teste ? 'Testar de novo' : 'Testar a pergunta agora'));
      b.type = 'button';
      b.disabled = testando.has(p.id);
      b.title = `Roda “${ultima.pergunta}” como você, no agente ${nomeAgente(p.agente_resposta || ultima.agente)} e na base de quem perguntou (gasta crédito da API)`;
      b.addEventListener('click', () => testar(p, li, b));
      acoes.append(b);
    }
    const outrosPedidos = d.pedidos.filter((x) => x.id !== p.id && aberto(x));
    if (outrosPedidos.length && !encerrado) {
      const grupo = el('div', 'pedido-juntar');
      const [lJ, sJ] = campoSelect('Juntar com', [['', 'Escolha o pedido igual…']].concat(
        outrosPedidos.map((x) => [String(x.id), `${x.id} · ${x.titulo.length > 60 ? `${x.titulo.slice(0, 60)}…` : x.titulo}`])), '', 'campo-juntar');
      const bJ = el('button', 'botao pequeno', 'Juntar');
      bJ.type = 'button';
      bJ.disabled = true;
      sJ.addEventListener('change', () => { bJ.disabled = !sJ.value; });
      bJ.addEventListener('click', () => juntar(p, li, Number(sJ.value), bJ));
      grupo.append(lJ, bJ);
      acoes.append(grupo);
    }
    if (acoes.childNodes.length) li.append(acoes);

    // teste mais recente
    if (testando.has(p.id)) {
      li.append(el('p', 'pedido-testando', `Testando: ${testando.get(p.id)}`));
    } else if (p.teste) {
      const ainda = (p.teste.consultas || []).some((c) => c.ferramenta === 'registrar_sugestao');
      const caixa = el('div', 'pedido-teste');
      const topo = el('div', 'pedido-teste-topo');
      const respondeu = !ainda && p.teste.status === 'ok';
      topo.append(el('span', 'rotulo-campo', `Último teste · ${quando(p.teste.criado_em)}`),
        selo(ainda ? 'Ainda falta a consulta' : respondeu ? 'Respondeu' : 'Deu erro', ainda ? 'aviso' : respondeu ? 'ok' : 'perigo'));
      if (respondeu && p.situacao !== 'resolvido') {
        const b = el('button', 'botao pequeno primario', 'Marcar como resolvido e avisar');
        b.type = 'button';
        b.addEventListener('click', () => alterar(p, li, { situacao: 'resolvido' }));
        topo.append(b);
      }
      caixa.append(topo);
      const det = el('details', 'item-resposta');
      const usadas = [...new Set((p.teste.consultas || []).map((c) => nomeConsulta(c.ferramenta)))];
      det.append(el('summary', '', 'Ver a resposta do teste'), textoResposta(p.teste.resposta));
      if (usadas.length) { const chips = el('div', 'chips'); usadas.forEach((c) => chips.append(el('span', 'chip', c))); det.append(chips); }
      caixa.append(det);
      li.append(caixa);
    }

    // as perguntas, com a resposta que o agente deu
    const det = el('details', 'item-resposta');
    det.append(el('summary', '', p.perguntas.length === 1 ? (correcao ? 'Ver a resposta errada' : 'Ver a resposta que o agente deu') : `Ver as ${num(p.perguntas.length)} perguntas e as respostas`));
    const ul = el('ul', 'pedido-perguntas');
    p.perguntas.slice().reverse().forEach((s) => {
      const item = el('li');
      if (p.perguntas.length > 1) item.append(el('p', 'pedido-pergunta', `“${s.pergunta}”`));
      item.append(meta([s.nome, nomeAgente(s.agente), quando(s.criado_em), s.falta !== p.titulo ? `${correcao ? 'comentário' : 'faltou'}: ${s.falta}` : '']));
      item.append(textoResposta(s.resposta));
      if (s.turno_id) item.append(botaoAbrir(s.turno_id, 'Abrir a conversa', 'fantasma'));
      ul.append(item);
    });
    det.append(ul);
    li.append(det);

    if (textos.has(p.id)) {
      const dt = el('details', 'item-resposta pedido-texto');
      dt.append(el('summary', '', 'Ver o texto copiado'));
      const t = el('textarea', 'campo-texto texto-copiado');
      t.readOnly = true;
      t.rows = 10;
      t.value = textos.get(p.id);
      t.setAttribute('aria-label', 'Texto do pedido para o Claude Code');
      dt.append(t);
      li.append(dt);
    }
    return li;
  }

  // --- 5a. consultas ao ERP: uso, série por dia, falhas e tempo (média, p95, últimos 7 dias) ---
  function diasDoMes() {
    const total = new Date(Number(d.mes.slice(0, 4)), Number(d.mes.slice(5, 7)), 0).getDate();
    const ate = d.mes_atual ? Number(hojeIso().slice(8, 10)) : total;
    return Array.from({ length: ate }, (_, i) => `${d.mes}-${String(i + 1).padStart(2, '0')}`);
  }

  const SVG = 'http://www.w3.org/2000/svg';
  function svg(tag, attrs) {
    const e = document.createElementNS(SVG, tag);
    Object.entries(attrs || {}).forEach(([k, v]) => e.setAttribute(k, v));
    return e;
  }

  // barras finas: chamadas por dia; a parte de cima em vermelho riscado são as falhas do dia
  function sparkline(c) {
    const dias = diasDoMes();
    const porDia = Object.fromEntries((c.serie || []).map((x) => [x.dia, x]));
    const maior = Math.max(1, ...(c.serie || []).map((x) => x.vezes));
    const larg = 3;
    const alt = 22;
    const s = svg('svg', { class: 'spark', viewBox: `0 0 ${dias.length * larg} ${alt + 2}`, preserveAspectRatio: 'none', role: 'img', focusable: 'false' });
    dias.forEach((dia, i) => {
      const x = porDia[dia];
      if (!x) { s.appendChild(svg('rect', { x: i * larg, y: alt + 1, width: larg - 1, height: 1, class: 'spark-zero' })); return; }
      const h = Math.max(2, (x.vezes / maior) * alt);
      const hf = x.erros ? Math.max(2, (x.erros / x.vezes) * h) : 0;
      if (h - hf > 0) s.appendChild(svg('rect', { x: i * larg, y: alt + 2 - h + hf, width: larg - 1, height: h - hf, class: 'spark-ok' }));
      if (hf) s.appendChild(svg('rect', { x: i * larg, y: alt + 2 - h, width: larg - 1, height: hf, class: 'spark-falha' }));
    });
    const pico = (c.serie || []).reduce((a, b) => (b.vezes > (a ? a.vezes : 0) ? b : a), null);
    const comFalha = (c.serie || []).filter((x) => x.erros > 0).length;
    s.setAttribute('aria-label', pico
      ? `Chamadas por dia: usada em ${plural((c.serie || []).length, 'dia', 'dias')}, pico de ${num(pico.vezes)} em ${ddmm(pico.dia)}${comFalha ? `; falhou em ${plural(comFalha, 'dia', 'dias')}` : '; sem falha'}.`
      : 'Sem chamadas no mês.');
    const t = svg('title');
    t.textContent = s.getAttribute('aria-label');
    s.appendChild(t);
    return s;
  }

  function desenharConsultas() {
    const corpo = document.querySelector('#tab-consultas tbody');
    corpo.innerHTML = '';
    if (!d.consultas.length) { vazio(corpo, 8, 'Nenhuma consulta no mês.'); return; }
    const maior = Math.max(...d.consultas.map((c) => c.vezes));
    d.consultas.forEach((c) => {
      const tr = el('tr', c.lenta_semana ? 'linha-alerta' : '');
      const tdNome = el('td');
      const b = el('button', 'link-celula celula-titulo', nomeConsulta(c.ferramenta));
      b.type = 'button';
      b.title = 'Ver as falhas e as chamadas mais lentas';
      b.addEventListener('click', () => abrirErrosConsulta(c, b));
      tdNome.append(b);
      const tdUso = el('td', 'col-uso');
      const linha = el('div', 'uso-linha-barra');
      linha.append(el('span', 'num-tab', `${num(c.vezes)}×`), barra(c.vezes / maior));
      tdUso.append(linha);
      const tdSpark = el('td', 'col-spark');
      tdSpark.append(sparkline(c));
      const tdErro = el('td', 'num');
      if (c.erros > 0) tdErro.append(el('span', 'txt-perigo', `${num(c.erros)} (${pct(c.erros / c.vezes)})`));
      else tdErro.append(el('span', 'txt-apagado', '—'));
      const tdTempo = el('td', 'num');
      if (c.ms_medio >= LENTA_MS) { tdTempo.append(selo('lenta', 'aviso'), document.createTextNode(` ${segundos(c.ms_medio)}`)); } else tdTempo.textContent = segundos(c.ms_medio);
      const tdP95 = el('td', 'num', c.p95 === null || c.p95 === undefined ? '—' : segundos(c.p95));
      const tdSemana = el('td', 'num');
      if (c.ms_semana === null || c.ms_semana === undefined) tdSemana.append(el('span', 'txt-apagado', 'sem uso'));
      else if (c.lenta_semana) {
        tdSemana.append(selo(`▲ ${String(c.fator_semana).replace('.', ',')}× a média`, 'aviso'), document.createTextNode(` ${segundos(c.ms_semana)}`));
      } else {
        tdSemana.textContent = segundos(c.ms_semana);
        if (c.vezes_semana < d.min_semana) tdSemana.title = `Só ${plural(c.vezes_semana, 'chamada', 'chamadas')} na semana: pouco para comparar.`;
      }
      tr.append(tdNome, tdUso, tdSpark, tdErro, tdTempo, tdP95, tdSemana, el('td', 'num txt-apagado', segundos(c.ms_max)));
      corpo.appendChild(tr);
    });
  }

  // gaveta com as falhas mais recentes e as chamadas mais lentas de uma consulta
  async function abrirErrosConsulta(c, origem) {
    const gaveta = $('gaveta');
    if (origem) abertoPor = origem;
    const minha = ++geracaoGaveta;
    const corpo = $('gaveta-corpo');
    corpo.innerHTML = '';
    corpo.append(el('p', 'discreto', 'Carregando…'));
    $('gaveta-titulo').textContent = nomeConsulta(c.ferramenta);
    $('gaveta-meta').textContent = `Consulta ao ERP · ${nomeMes(d.mes)}`;
    if (!gaveta.open) gaveta.showModal();
    try {
      const r = await api(`/api/uso/consultas/${encodeURIComponent(c.ferramenta)}/erros${mes ? `?mes=${mes}` : ''}`);
      if (minha !== geracaoGaveta) return;
      corpo.innerHTML = '';
      const dl = el('dl', 'gaveta-numeros');
      [['Chamadas', num(r.vezes)], ['Falhas', r.falhas ? `${num(r.falhas)} (${pct(r.falhas / r.vezes)})` : 'nenhuma'],
        ['Tempo médio', segundos(c.ms_medio)], ['p95', c.p95 == null ? '—' : segundos(c.p95)],
        ['Últimos 7 dias', c.ms_semana == null ? 'sem uso' : segundos(c.ms_semana)], ['Mais lenta', segundos(c.ms_max)],
      ].forEach(([k, v]) => { const x = el('div'); x.append(el('dt', '', k), el('dd', '', v)); dl.append(x); });
      corpo.append(dl);
      const lista = (titulo, itens, vazioTexto) => {
        const sec = el('section', 'gaveta-secao');
        sec.append(el('h3', '', titulo));
        if (!itens.length) { sec.append(el('p', 'discreto pequeno-texto', vazioTexto)); corpo.append(sec); return; }
        const ol = el('ol', 'gaveta-consultas');
        itens.forEach((x) => {
          const li = el('li', x.ok ? '' : 'falhou');
          const topo = el('div', 'gc-topo');
          topo.append(el('strong', '', `${quando(x.criado_em)} · ${x.nome}`), el('span', `gc-tempo${x.ms >= LENTA_MS ? ' txt-perigo' : ''}`, segundos(x.ms)));
          if (!x.ok) topo.append(selo('Falhou', 'perigo'));
          li.append(topo);
          if (x.erro) li.append(el('p', 'gc-erro', x.erro));
          const params = Object.entries(typeof x.entrada === 'object' && x.entrada ? x.entrada : {});
          if (params.length) {
            const chips = el('div', 'chips');
            params.forEach(([k, v]) => chips.append(el('span', 'chip chip-param', `${k}: ${valorParametro(v)}`)));
            li.append(chips);
          }
          if (x.pergunta) li.append(el('p', 'gc-pergunta', `“${x.pergunta}”`));
          if (x.turno_id) li.append(botaoAbrir(x.turno_id, 'Abrir a conversa', 'fantasma'));
          ol.append(li);
        });
        sec.append(ol);
        corpo.append(sec);
      };
      lista(r.falhas > r.erros.length ? `Falhas mais recentes (${num(r.erros.length)} de ${num(r.falhas)})` : `Falhas (${num(r.falhas)})`, r.erros, 'Nenhuma falha no mês.');
      lista('Chamadas mais lentas', r.lentas, 'Sem chamadas no mês.');
      $('gaveta-fechar').focus();
    } catch (e) {
      if (minha !== geracaoGaveta || e.message === 'sessão') return;
      corpo.innerHTML = '';
      const p = el('p', 'login-erro', `Não deu para abrir (${e.message}).`);
      p.setAttribute('role', 'alert');
      corpo.append(p);
    }
  }

  // --- 5b. perguntas do mês (busca e filtros no servidor, em páginas) ---
  function botaoFiltrarPessoa(u) {
    const b = el('button', 'link-celula celula-titulo', u.nome);
    b.type = 'button';
    b.title = `Ver as perguntas de ${u.nome}`;
    b.addEventListener('click', () => {
      filtro.pessoa = u.login;
      preencherFiltros();
      carregarPerguntas(true);
      irPara('sec-recentes');
    });
    return b;
  }

  function preencherFiltros() {
    const fp = $('filtro-pessoa');
    const fa = $('filtro-agente');
    const fb = $('filtro-base');
    const nomes = d.por_usuario.filter((u) => !u.sistema).map((u) => [u.login, u.nome])
      .sort((a, b) => a[1].localeCompare(b[1], 'pt-BR'));
    // quem veio no endereço mas não perguntou neste mês continua na lista (o filtro mostra "nenhuma pergunta")
    if (filtro.pessoa && filtro.pessoa !== '*' && !nomes.some(([l]) => l === filtro.pessoa)) nomes.push([filtro.pessoa, filtro.pessoa]);
    fp.length = 1;
    nomes.forEach(([login, nome]) => fp.add(new Option(nome, login)));
    if (scripts().length || filtro.pessoa === '*') fp.add(new Option('Tudo, com os scripts', '*'));
    fp.value = filtro.pessoa;
    fa.length = 1;
    Object.keys(d.agentes).forEach((a) => fa.add(new Option(nomeAgente(a), a)));
    fa.value = d.agentes[filtro.agente] ? filtro.agente : '';
    filtro.agente = fa.value;
    fb.length = 1;
    (d.bases || []).forEach((x) => fb.add(new Option(x.titulo, x.nome)));
    fb.hidden = (d.bases || []).length < 2;
    fb.value = (d.bases || []).some((x) => x.nome === filtro.base) ? filtro.base : '';
    filtro.base = fb.value;
    $('filtro-texto').value = filtro.q;
  }

  function parametros(extra = {}) {
    const p = new URLSearchParams();
    if (mes) p.set('mes', mes);
    Object.entries({ ...filtro, ...extra }).forEach(([k, v]) => { if (v !== '' && v !== undefined && v !== null) p.set(k, v); });
    return p;
  }

  function gravarEndereco() {
    window.EstadoUrl.gravar('uso', { mes, ...filtro });
    const sufixo = (p) => { const t = p.toString(); return t ? `?${t}` : ''; };
    const soMes = new URLSearchParams(mes ? { mes } : {});
    $('csv-pessoas').href = `/api/uso/exportar/pessoas.csv${sufixo(soMes)}`;
    $('csv-consultas').href = `/api/uso/exportar/consultas.csv${sufixo(soMes)}`;
    $('csv-perguntas').href = `/api/uso/exportar/perguntas.csv${sufixo(parametros())}`;
    $('limpar-filtros').hidden = !(filtro.pessoa || filtro.agente || filtro.base || filtro.q);
  }

  // doZero: recomeça a lista; quantas: linhas a trazer de uma vez (recarga automática mantém o que já estava aberto)
  async function carregarPerguntas(doZero, quantas = PASSO_RECENTES) {
    const minha = doZero ? ++geracaoPerg : geracaoPerg;
    if (doZero) { perguntas = []; totalPerguntas = 0; }
    const ultima = perguntas.length ? perguntas[perguntas.length - 1].id : '';
    gravarEndereco();
    const mais = $('mais-recentes');
    mais.disabled = true;
    const erro = $('recentes-erro');
    try {
      const r = await api(`/api/uso/perguntas?${parametros({ antes_de: ultima, limite: Math.min(100, Math.max(PASSO_RECENTES, quantas)) })}`);
      if (minha !== geracaoPerg) return;
      perguntas = perguntas.concat(r.perguntas);
      totalPerguntas = r.total;
      erro.hidden = true;
      desenharRecentes();
    } catch (e) {
      if (minha !== geracaoPerg || e.message === 'sessão') return;
      erro.textContent = `Não deu para carregar as perguntas (${e.message}).`;
      erro.hidden = false;
    } finally {
      if (minha === geracaoPerg) mais.disabled = false;
    }
  }

  function desenharRecentes() {
    const corpo = document.querySelector('#tab-recentes tbody');
    corpo.innerHTML = '';
    const filtrando = filtro.pessoa || filtro.agente || filtro.base || filtro.q;
    const partes = [`${plural(totalPerguntas, 'pergunta', 'perguntas')} em ${nomeMes(d.mes, false).toLowerCase()}`];
    if (filtrando) partes.push('com os filtros');
    if (filtro.pessoa !== '*' && scripts().length) partes.push('scripts escondidos');
    $('recentes-sub').textContent = `${partes.join(' · ')}. Clique na pergunta para abrir a conversa.`;
    if (!perguntas.length) vazio(corpo, 5, filtrando ? 'Nenhuma pergunta com esses filtros.' : 'Nenhuma pergunta das pessoas no mês.');
    perguntas.forEach((t) => {
      const tr = el('tr', t.sistema ? 'linha-script' : '');
      const tdPessoa = el('td');
      tdPessoa.append(el('span', 'celula-titulo', t.nome), el('span', 'celula-sub', nomeAgente(t.agente)));
      const tdPerg = el('td', 'col-pergunta');
      const abrir = el('button', 'link-pergunta texto-pergunta', t.pergunta);
      abrir.type = 'button';
      abrir.title = 'Abrir a conversa';
      abrir.addEventListener('click', () => abrirTurno(t.id, abrir));
      tdPerg.append(abrir);
      if (t.status === 'erro') tdPerg.append(selo('Deu erro', 'perigo'));
      if (t.errada) tdPerg.append(selo('Marcada como errada', 'aviso'));
      const tdCons = el('td', 'col-consultas');
      const nomes = [...new Set(t.consultas.map((c) => nomeConsulta(c.ferramenta)))];
      if (!nomes.length) tdCons.append(el('span', 'txt-apagado', '—'));
      nomes.slice(0, 3).forEach((n) => tdCons.append(el('span', 'chip', n)));
      if (nomes.length > 3) { const mais = el('span', 'chip', `+${nomes.length - 3}`); mais.title = nomes.slice(3).join(', '); tdCons.append(mais); }
      tr.append(el('td', 'col-quando', quando(t.criado_em)), tdPessoa, tdPerg, tdCons,
        el('td', 'num', t.status === 'andando' ? '…' : dolar(t.custo_usd)));
      corpo.appendChild(tr);
    });
    const mais = $('mais-recentes');
    const faltam = totalPerguntas - perguntas.length;
    mais.hidden = faltam <= 0;
    mais.textContent = `Mostrar mais (${num(Math.min(PASSO_RECENTES, faltam))} de ${num(faltam)})`;
  }

  // --- gaveta: a conversa de uma pergunta ---
  let abertoPor = null;
  let geracaoGaveta = 0;

  function botaoAbrir(turnoId, texto, estilo) {
    const b = el('button', `botao pequeno${estilo ? ` ${estilo}` : ''}`, texto);
    b.type = 'button';
    b.addEventListener('click', () => abrirTurno(turnoId, b));
    return b;
  }

  function valorParametro(v) {
    if (v === null || v === undefined || v === '') return '—';
    return typeof v === 'object' ? JSON.stringify(v) : String(v);
  }

  async function abrirTurno(turnoId, origem) {
    const gaveta = $('gaveta');
    if (origem) abertoPor = origem;
    const minha = ++geracaoGaveta;
    const corpo = $('gaveta-corpo');
    corpo.innerHTML = '';
    corpo.append(el('p', 'discreto', 'Carregando…'));
    $('gaveta-titulo').textContent = 'Pergunta';
    $('gaveta-meta').textContent = '';
    if (!gaveta.open) gaveta.showModal();
    try {
      const { turno: t } = await api(`/api/uso/turno/${turnoId}`);
      if (minha === geracaoGaveta) desenharGaveta(t);
    } catch (e) {
      if (minha !== geracaoGaveta || e.message === 'sessão') return;
      corpo.innerHTML = '';
      const p = el('p', 'login-erro', `Não deu para abrir (${e.message}).`);
      p.setAttribute('role', 'alert');
      corpo.append(p);
    }
  }

  function desenharGaveta(t) {
    $('gaveta-meta').textContent = `${t.nome} · ${nomeAgente(t.agente)} · ${quando(t.criado_em)} · turno ${t.id}`;
    $('gaveta-titulo').textContent = t.pergunta;
    const corpo = $('gaveta-corpo');
    corpo.innerHTML = '';
    corpo.scrollTop = 0;

    const selos = el('div', 'gaveta-selos');
    const nivel = { ok: 'ok', erro: 'perigo', recusado: 'aviso', incompleto: 'aviso', andando: 'info' }[t.status] || 'inativo';
    const nomeStatus = { ok: 'Respondida', erro: 'Deu erro', recusado: 'Recusada', incompleto: 'Incompleta', andando: 'Rodando' }[t.status] || t.status;
    selos.append(selo(nomeStatus, nivel));
    if (t.avaliacao) selos.append(selo(t.avaliacao.conferida_em ? 'Errada · conferida' : 'Marcada como errada', 'aviso'));
    corpo.append(selos);
    if (t.avaliacao && t.avaliacao.comentario) {
      const q = el('blockquote', 'item-comentario');
      q.append(el('span', 'rotulo-campo', `Comentário de ${t.nome} · ${quando(t.avaliacao.criado_em)}`), el('span', '', t.avaliacao.comentario));
      corpo.append(q);
    }
    if (t.avaliacao && t.avaliacao.anexos && t.avaliacao.anexos.length) corpo.append(anexosErrada(t.avaliacao.anexos));

    const secResp = el('section', 'gaveta-secao');
    secResp.append(el('h3', '', 'Resposta do agente'));
    const cartao = el('div', 'cartao gaveta-resposta');
    cartao.innerHTML = window.Markdown.html(t.resposta || '(sem texto)');  // markdown.js escapa o HTML
    secResp.append(cartao);
    corpo.append(secResp);

    const secCons = el('section', 'gaveta-secao');
    const consultasUteis = t.consultas.filter((c) => c.ferramenta !== 'registrar_sugestao');
    const sugestoes = t.consultas.filter((c) => c.ferramenta === 'registrar_sugestao');
    secCons.append(el('h3', '', consultasUteis.length ? `Consultas ao ERP (${num(consultasUteis.length)})` : 'Consultas ao ERP'));
    if (!consultasUteis.length) secCons.append(el('p', 'discreto pequeno-texto', 'O agente respondeu sem consultar o banco.'));
    const lista = el('ol', 'gaveta-consultas');
    consultasUteis.forEach((c) => {
      const li = el('li', c.ok ? '' : 'falhou');
      const topo = el('div', 'gc-topo');
      topo.append(el('strong', '', nomeConsulta(c.ferramenta)), el('span', `gc-tempo${c.ms >= LENTA_MS ? ' txt-perigo' : ''}`, segundos(c.ms)));
      if (!c.ok) topo.append(selo('Falhou', 'perigo'));
      li.append(topo);
      const params = Object.entries(c.entrada || {});
      if (params.length) {
        const chips = el('div', 'chips');
        params.forEach(([k, v]) => chips.append(el('span', 'chip chip-param', `${k}: ${valorParametro(v)}`)));
        li.append(chips);
      }
      if (c.erro) li.append(el('p', 'gc-erro', c.erro));
      lista.append(li);
    });
    if (consultasUteis.length) secCons.append(lista);
    sugestoes.forEach((c) => {
      const q = el('blockquote', 'item-comentario info');
      q.append(el('span', 'rotulo-campo', 'Consulta que faltou, segundo o agente'), el('span', '', valorParametro((c.entrada || {}).falta || c.entrada)));
      secCons.append(q);
    });
    corpo.append(secCons);

    const u = t.uso;
    const secCusto = el('section', 'gaveta-secao');
    secCusto.append(el('h3', '', 'Custo e tokens'));
    const dl = el('dl', 'gaveta-numeros');
    const totalEntrada = u.entrada + u.cache_gravado + u.cache_lido;
    [
      ['Custo', dolar(t.custo_usd)],
      ['Chamadas à API', num(u.chamadas)],
      ['Tokens de entrada', num(totalEntrada)],
      ['Lidos do cache', totalEntrada ? `${num(u.cache_lido)} (${pct(u.cache_lido / totalEntrada)})` : '—'],
      ['Tokens de saída', num(u.saida)],
      ['Modelo', u.modelos || '—'],
    ].forEach(([k, v]) => { const x = el('div'); x.append(el('dt', '', k), el('dd', '', v)); dl.append(x); });
    secCusto.append(dl);
    corpo.append(secCusto);

    if (t.conversa.length > 1) {
      const secConv = el('section', 'gaveta-secao');
      secConv.append(el('h3', '', `A conversa inteira (${num(t.conversa.length)} perguntas)`));
      const ol = el('ol', 'gaveta-conversa');
      t.conversa.forEach((x) => {
        const li = el('li', x.id === t.id ? 'atual' : '');
        if (x.id === t.id) {
          li.setAttribute('aria-current', 'true');
          li.append(el('span', 'gconv-pergunta', x.pergunta));
        } else {
          const b = el('button', 'link-pergunta gconv-pergunta', x.pergunta);
          b.type = 'button';
          b.addEventListener('click', () => abrirTurno(x.id));
          li.append(b);
        }
        const m = [quando(x.criado_em), dolar(x.custo_usd)];
        if (x.status === 'erro') m.push('deu erro');
        if (x.errada) m.push('marcada como errada');
        li.append(el('span', 'gconv-meta', m.join(' · ')));
        ol.append(li);
      });
      secConv.append(ol);
      corpo.append(secConv);
    }
    $('gaveta-fechar').focus();
  }

  function fecharGaveta() {
    const gaveta = $('gaveta');
    if (gaveta.open) gaveta.close();
  }

  // --- rodapé: como é calculado ---
  function desenharComoCalcula() {
    const ul = $('como-calcula');
    ul.innerHTML = '';
    const pr = d.precos;
    [
      `Modelo em uso: ${d.modelo}, esforço ${d.esforco}.`,
      pr ? `Preço por milhão de tokens: ${dolar(pr[0])} de entrada, ${dolar(pr[1])} de saída e ${dolar(pr[2])} de leitura do cache (gravar no cache custa 1,25× a entrada).` : '',
      'O gasto é somado a cada chamada à API. Uma pergunta pode ter várias chamadas (uma por consulta ao ERP).',
      `Crédito do mês: ${dolar(d.credito_mensal)} (aba Configurações, ou CREDITO_MENSAL_USD no .env). Quando acaba, nenhum agente responde até o mês virar.`,
      `Limite padrão por pessoa: ${dolar(d.limite_usuario)} por mês (aba Configurações, ou LIMITE_MENSAL_USUARIO_USD). Quem tem limite próprio (dado em Usuários) usa o dele.`,
      'Previsão: gasto do mês + média por dia das pessoas nos últimos 7 dias × dias que faltam. Scripts (como a comparação de modelos) contam no gasto, mas não no ritmo.',
      `Consultas ao ERP: p95 = 95% das chamadas do mês terminaram nesse tempo ou menos. “Últimos 7 dias” é a média desde ${quando(d.semana_desde)}; ganha destaque quando passa de ${String(d.fator_lenta).replace('.', ',')}× a média do mês com pelo menos ${d.min_semana} chamadas na semana.`,
    ].filter(Boolean).forEach((t) => ul.appendChild(el('li', '', t)));
  }

  // --- carga ---
  function mostrarErro(texto) {
    const p = $('uso-erro');
    p.textContent = texto;
    p.hidden = !texto;
  }

  async function carregar() {
    const minha = ++geracaoUso;
    const manter = perguntas.length;  // mesma quantidade de perguntas abertas, se o mês não mudar
    const mesAntes = d && d.mes;
    const botao = $('uso-atualizar');
    botao.disabled = true;
    try {
      let resp = await fetch(`/api/uso${mes ? `?mes=${mes}` : ''}`, { credentials: 'same-origin' });
      if (resp.status === 400 && mes) {  // mês do endereço que não vale (ou ainda não chegou): volta ao atual
        mes = '';
        resp = await fetch('/api/uso', { credentials: 'same-origin' });
      }
      if (resp.status === 401) { window.location.href = '/login'; return; }
      if (!resp.ok) throw new Error(`Erro ${resp.status}`);
      const novo = await resp.json();
      if (minha !== geracaoUso) return;  // outro mês já foi pedido depois deste
      d = novo;
      if (d.mes_atual) mes = '';
      carregadoEm = Date.now();
      mostrarErro('');
      $('uso-periodo').textContent = `${nomeMes(d.mes)}${d.mes_atual ? '' : ' · mês fechado'} · modelo ${d.modelo}`;
      $('uso-atualizado').textContent = `Atualizado às ${d.agora.slice(11, 16)}`;
      $('mes-rotulo').textContent = nomeMes(d.mes);
      $('mes-seguinte').disabled = d.mes_atual;
      $('mes-atual').hidden = d.mes_atual;
      desenharOrcamento();
      desenharComparacao();
      desenharAtencao();
      desenharDias();
      desenharAgentes();
      desenharPessoas();
      desenharQualidade();
      desenharConsultas();
      preencherFiltros();
      carregarPerguntas(true, d.mes === mesAntes ? manter : PASSO_RECENTES);
      desenharComoCalcula();
      document.dispatchEvent(new CustomEvent('uso:mes', { detail: { mes, dados: d } }));
    } catch (e) {
      if (minha === geracaoUso) mostrarErro(`Não deu para carregar os números (${e.message}). Tente “Atualizar”.`);
    } finally {
      if (minha === geracaoUso) botao.disabled = false;
    }
  }

  // --- eventos ---
  $('uso-atualizar').addEventListener('click', carregar);
  $('mostrar-conferidas').addEventListener('click', () => { verConferidas = !verConferidas; desenharQualidade(); });
  const segs = [$('seg-erradas'), $('seg-sugestoes')];
  segs.forEach((b, i) => {
    b.addEventListener('click', () => trocarQualidade(i ? 'sugestoes' : 'erradas'));
    b.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
      e.preventDefault();
      trocarQualidade(i ? 'erradas' : 'sugestoes', true);
    });
  });
  [['filtro-pessoa', 'pessoa'], ['filtro-agente', 'agente'], ['filtro-base', 'base']].forEach(([id, chave]) => $(id).addEventListener('change', () => {
    filtro[chave] = $(id).value;
    carregarPerguntas(true);
  }));
  let esperaBusca;
  $('filtro-texto').addEventListener('input', () => {
    clearTimeout(esperaBusca);
    esperaBusca = setTimeout(() => {
      const q = $('filtro-texto').value.trim();
      if (q === filtro.q) return;
      filtro.q = q;
      carregarPerguntas(true);
    }, 300);
  });
  $('limpar-filtros').addEventListener('click', () => {
    Object.assign(filtro, { pessoa: '', agente: '', base: '', q: '' });
    preencherFiltros();
    carregarPerguntas(true);
    $('filtro-texto').focus();
  });
  $('mais-recentes').addEventListener('click', () => carregarPerguntas(false));

  // mês: ‹ ›. Conta a partir do mês pedido (não do que já chegou), para cliques rápidos somarem certo.
  const mesHoje = () => (d ? d.agora.slice(0, 7) : '');
  const mesPedido = () => mes || mesHoje();
  function irMes(novo) {
    mes = novo && novo < mesHoje() ? novo : '';
    $('mes-rotulo').textContent = nomeMes(mesPedido());
    $('mes-seguinte').disabled = !mes;
    carregar();
  }
  $('mes-anterior').addEventListener('click', () => d && irMes(somarMes(mesPedido(), -1)));
  $('mes-seguinte').addEventListener('click', () => d && mes && irMes(somarMes(mesPedido(), 1)));
  $('mes-atual').addEventListener('click', () => { irMes(''); $('mes-anterior').focus(); });

  // gaveta: fecha no ✕, no Esc (do próprio dialog) e no clique fora; o foco volta para onde estava
  const gaveta = $('gaveta');
  $('gaveta-fechar').addEventListener('click', fecharGaveta);
  gaveta.addEventListener('click', (e) => { if (e.target === gaveta) fecharGaveta(); });
  gaveta.addEventListener('close', () => {
    geracaoGaveta += 1;
    if (abertoPor && document.contains(abertoPor)) abertoPor.focus();
    abertoPor = null;
  });
  const grafico = $('grafico-dias');
  grafico.addEventListener('mouseover', (e) => mostrarDica(e.target.closest('.gd-col')));
  grafico.addEventListener('mouseleave', () => mostrarDica(null));
  grafico.addEventListener('focusin', (e) => mostrarDica(e.target.closest('.gd-col')));
  grafico.addEventListener('focusout', () => mostrarDica(null));
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') mostrarDica(null); });
  // voltou para a aba do navegador depois de um tempo: atualiza sozinho
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && Date.now() - carregadoEm > 60000 && !gaveta.open) carregar();
  });

  // o que a aba Análise (analise.js) usa desta tela: formatação, gaveta, mês escolhido e a fila de pedidos
  window.Uso = {
    el, selo, vazio, api, dolar, num, pct, segundos, plural, ddmm, quando, nomeMes, abrirTurno, nomeAgente,
    mes: () => mes,
    mesEscolhido: () => (d ? d.mes : ''),
    recarregar: () => carregar(),
    verFila() {  // vai para a fila de pedidos na aba Gasto do mês
      $('aba-uso').click();
      irPara('sec-qualidade', () => trocarQualidade('sugestoes'));
    },
    irParaPedido(pedido) {  // o pedido criado pela Análise entra na fila desta aba
      if (!d) return;
      if (!d.pedidos.some((x) => x.id === pedido.id)) d.pedidos.unshift(pedido);
      desenharQualidade();
      desenharAtencao();
    },
  };

  carregar();
})();
