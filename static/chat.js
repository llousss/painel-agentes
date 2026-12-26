// Tela de conversa com o agente. A pergunta vai por POST e o andamento é lido a cada segundo
// (/api/turnos/<id>) até a resposta chegar. O texto do agente vem em Markdown simples e é montado aqui,
// sempre escapando o HTML antes.
(() => {
  'use strict';
  const csrf = document.querySelector('meta[name="csrf"]').content;
  const admin = document.querySelector('.casca').dataset.admin === '1';
  const el = (id) => document.getElementById(id);
  const mensagens = el('mensagens');
  const vazio = el('vazio');
  const lista = el('lista-conversas');
  const campo = el('pergunta');
  const enviar = el('enviar');
  const NOMES = JSON.parse(el('rotulos').textContent);
  const agenteNome = document.querySelector('.casca').dataset.agente;
  let conversaAtual = null;
  let ocupado = false;
  let geracao = 0;

  async function api(url, opcoes = {}) {
    const resp = await fetch(url, {
      ...opcoes,
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf, ...(opcoes.headers || {}) },
      credentials: 'same-origin',
    });
    if (resp.status === 401) { window.location.href = '/login'; throw new Error('sessão'); }
    let dados = {};
    try { dados = await resp.json(); } catch (e) { /* resposta sem JSON */ }
    if (!resp.ok) {
      const erro = new Error(dados.erro || `Erro ${resp.status}`);
      erro.status = resp.status;
      throw erro;
    }
    return dados;
  }

  // Markdown simples das respostas: static/markdown.js (o mesmo da tela Uso e custos)
  const markdown = window.Markdown.html;

  // --- datas ---
  function quando(texto) {
    if (!texto) return '';
    const d = new Date(texto.replace(' ', 'T'));
    const agora = new Date();
    const mesmoDia = d.toDateString() === agora.toDateString();
    const hora = d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
    if (mesmoDia) return `hoje, ${hora}`;
    const ontem = new Date(agora); ontem.setDate(agora.getDate() - 1);
    if (d.toDateString() === ontem.toDateString()) return `ontem, ${hora}`;
    return d.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' }) + `, ${hora}`;
  }
  const dolar = (v) => 'US$ ' + Number(v || 0).toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  // --- mensagens na tela ---
  function rolarFim() { mensagens.scrollTop = mensagens.scrollHeight; }

  function msgUsuario(texto) {
    const div = document.createElement('div');
    div.className = 'msg usuario';
    const balao = document.createElement('div');
    balao.className = 'balao';
    balao.textContent = texto;
    div.appendChild(balao);
    mensagens.appendChild(div);
    return div;
  }

  function msgAgente() {
    const div = document.createElement('div');
    div.className = 'msg agente';
    div.innerHTML = '<div class="cartao"><div class="andamento"><span class="girando" aria-hidden="true"></span><span class="passo">Na fila…</span></div></div><div class="rodape-msg"></div>';
    mensagens.appendChild(div);
    return div;
  }

  function preencher(div, turno) {
    const cartao = div.querySelector('.cartao');
    const rodape = div.querySelector('.rodape-msg');
    if (turno.status === 'andando') {
      cartao.innerHTML = '<div class="andamento"><span class="girando" aria-hidden="true"></span><span class="passo"></span></div>';
      cartao.querySelector('.passo').textContent = turno.passo || 'Pensando…';
      return;
    }
    div.classList.toggle('erro', turno.status === 'erro');
    cartao.innerHTML = markdown(turno.resposta || '');
    if (turno.status === 'ok') botoesExcel(cartao);
    rodape.innerHTML = '';
    const consultas = turno.consultas || [];
    if (consultas.length) {
      const rotulo = document.createElement('span');
      rotulo.textContent = 'Consultou:';
      rodape.appendChild(rotulo);
      const vistos = new Map();
      consultas.forEach((c) => {
        const nome = NOMES[c.ferramenta] || c.ferramenta;
        const chave = nome + (c.ok ? '' : '!');
        vistos.set(chave, { nome, ok: c.ok, vezes: (vistos.get(chave)?.vezes || 0) + 1 });
      });
      vistos.forEach((v) => {
        const chip = document.createElement('span');
        chip.className = 'chip' + (v.ok ? '' : ' falhou');
        chip.textContent = v.nome + (v.vezes > 1 ? ` ×${v.vezes}` : '') + (v.ok ? '' : ' (erro)');
        rodape.appendChild(chip);
      });
    }
    if (admin && turno.custo_usd) {
      const custo = document.createElement('span');
      custo.textContent = dolar(turno.custo_usd);
      rodape.appendChild(custo);
    }
    if (turno.id && turno.status === 'ok') avaliacao(div, turno);
  }

  // --- "Baixar Excel" em cada tabela da resposta: manda as células já na tela e recebe o .xlsx (sem custo de IA) ---
  function botoesExcel(cartao) {
    cartao.querySelectorAll('.tabela-rolavel').forEach((caixa) => {
      const tabela = caixa.querySelector('table');
      const barra = document.createElement('div');
      barra.className = 'tabela-acoes';
      const botao = document.createElement('button');
      botao.type = 'button';
      botao.className = 'botao fantasma pequeno';
      botao.textContent = 'Baixar Excel';
      botao.addEventListener('click', () => baixarExcel(tabela, botao));
      barra.appendChild(botao);
      caixa.after(barra);
    });
  }

  function tituloDaTabela(tabela) {
    // o título ou a frase logo antes da tabela dá o nome do arquivo e da aba
    let anterior = tabela.closest('.tabela-rolavel').previousElementSibling;
    while (anterior && anterior.classList.contains('tabela-acoes')) anterior = anterior.previousElementSibling;
    if (anterior && !/^(P|H3)$/.test(anterior.tagName)) anterior = null;
    const texto = (anterior && anterior.textContent || '').replace(/[:：]\s*$/, '').trim();
    return (texto && texto.length <= 60 ? texto : '') || `${agenteNome} - tabela`;
  }

  async function baixarExcel(tabela, botao) {
    const celulas = (tr) => Array.from(tr.children).map((c) => c.textContent.trim());
    const corpo = {
      titulo: tituloDaTabela(tabela),
      cabecalho: celulas(tabela.querySelector('thead tr')),
      linhas: Array.from(tabela.querySelectorAll('tbody tr')).map(celulas),
    };
    const texto = botao.textContent;
    botao.disabled = true;
    botao.textContent = 'Gerando…';
    try {
      const resp = await fetch('/api/exportar/tabela', {
        method: 'POST', credentials: 'same-origin', body: JSON.stringify(corpo),
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      });
      if (resp.status === 401) { window.location.href = '/login'; return; }
      if (!resp.ok) {
        let erro = `Erro ${resp.status}`;
        try { erro = (await resp.json()).erro || erro; } catch (e) { /* sem JSON */ }
        throw new Error(erro);
      }
      const nome = (/filename="([^"]+)"/.exec(resp.headers.get('Content-Disposition') || '') || [])[1] || 'tabela.xlsx';
      const url = URL.createObjectURL(await resp.blob());
      const link = document.createElement('a');
      link.href = url;
      link.download = nome;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      botao.textContent = texto;
    } catch (erro) {
      botao.textContent = 'Não deu para gerar';
      botao.title = erro.message;
      setTimeout(() => { botao.textContent = texto; botao.title = ''; }, 4000);
    } finally {
      botao.disabled = false;
    }
  }

  // --- botão "resposta errada": marca a resposta (com comentário e anexos opcionais) para o TI revisar ---
  // anexos: print (também colado com Ctrl+V), PDF, Excel, Word, CSV ou TXT; até 5 por resposta, 10 MB cada
  const ANEXO_EXTENSOES = ['.png', '.jpg', '.jpeg', '.gif', '.webp', '.pdf', '.xlsx', '.xls', '.docx', '.doc', '.csv', '.txt'];
  const ANEXO_LIMITE = 10 * 1024 * 1024;
  const ANEXO_MAX = 5;

  function tamanho(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} MB`;
  }

  function botaoPequeno(texto, aoClicar) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'botao fantasma pequeno';
    b.textContent = texto;
    b.addEventListener('click', aoClicar);
    return b;
  }

  // lista dos anexos já guardados (link para abrir e "Tirar"); depois(anexos) redesenha quem a mostra
  function listaAnexos(turno, depois) {
    const ul = document.createElement('ul');
    ul.className = 'anexos-errada';
    turno.anexos.forEach((a) => {
      const li = document.createElement('li');
      const link = document.createElement('a');
      link.href = `/api/anexos/${encodeURIComponent(a.id)}`;
      link.target = '_blank';
      link.rel = 'noopener';
      link.textContent = a.nome;
      const tam = document.createElement('span');
      tam.className = 'discreto';
      tam.textContent = tamanho(a.tamanho);
      const tirar = botaoPequeno('Tirar', async () => {
        tirar.disabled = true;
        try {
          const r = await api(`/api/anexos/${encodeURIComponent(a.id)}/remover`, { method: 'POST', body: '{}' });
          depois(r.anexos);
        } catch (e) {
          tirar.disabled = false;
          if (e.message !== 'sessão') alert(e.message);
        }
      });
      tirar.title = `Tirar ${a.nome}`;
      li.append(link, tam);
      if (window.PreviaPlanilha?.tem(a.nome)) {
        const ver = botaoPequeno('Prévia', () => window.PreviaPlanilha.abrir(a));
        ver.title = `Ver ${a.nome} sem baixar`;
        li.append(ver);
      }
      li.append(tirar);
      ul.appendChild(li);
    });
    return ul;
  }

  function avaliacao(div, turno) {
    turno = { ...turno, anexos: turno.anexos || [] };
    const rodape = div.querySelector('.rodape-msg');
    div.querySelector('.avaliar')?.remove();
    const caixa = document.createElement('div');
    caixa.className = 'avaliar';
    rodape.appendChild(caixa);
    div.classList.toggle('marcada', !!turno.errada);
    if (turno.errada) {
      const aviso = document.createElement('span');
      aviso.className = 'marcada-errada';
      aviso.textContent = 'Marcada como errada' + (turno.comentario_erro ? `: “${turno.comentario_erro}”` : '');
      // o TI abriu a correção (pedido na fila): em correção enquanto aberta, corrigida quando resolvida
      if (turno.correcao) {
        const situacao = document.createElement('span');
        const corrigida = turno.correcao === 'resolvido';
        situacao.className = `selo-correcao${corrigida ? ' corrigida' : ''}`;
        situacao.textContent = corrigida ? `Corrigida pelo TI${turno.correcao_em ? ` em ${turno.correcao_em.slice(8, 10)}/${turno.correcao_em.slice(5, 7)}` : ''}: pergunte de novo`
          : turno.correcao === 'descartado' ? 'O TI conferiu e não mudou a resposta' : 'Em correção pelo TI';
        caixa.append(situacao);
      }
      const editar = botaoPequeno(turno.anexos.length ? 'Editar' : 'Editar / anexar', () => abrirFormulario(div, turno, caixa));
      const desfazer = botaoPequeno('Desfazer', () => {
        if (turno.anexos.length && !confirm('Desfazer apaga também os anexos. Continuar?')) return;
        enviarAvaliacao(div, turno, { errada: false }, [], desfazer);
      });
      caixa.prepend(aviso);  // a situação da correção (se houver) vem logo depois da marca
      caixa.append(editar, desfazer);
      if (turno.anexos.length) caixa.appendChild(listaAnexos(turno, (anexos) => avaliacao(div, { ...turno, anexos })));
      return;
    }
    caixa.appendChild(botaoPequeno('Resposta errada', () => abrirFormulario(div, turno, caixa)));
  }

  function abrirFormulario(div, turno, caixa) {
    caixa.innerHTML = '';
    const novos = [];  // File escolhidos/colados, ainda não enviados
    const form = document.createElement('form');
    form.className = 'form-errada';
    form.innerHTML = '<label class="discreto">O que estava errado? (opcional)</label>'
      + '<textarea rows="2" maxlength="500" placeholder="Ex.: o número certo é 31; essa venda já foi entregue"></textarea>'
      + '<div class="anexar-linha"><button type="button" class="botao fantasma pequeno anexar">Anexar arquivo</button>'
      + '<span class="discreto">ou cole um print (Ctrl+V) · PDF, Excel, Word, CSV, imagem · até 10 MB</span>'
      + '<input type="file" multiple hidden></div>'
      + '<ul class="anexos-novos"></ul><p class="anexo-erro" role="alert"></p>'
      + '<div class="acoes"><button type="submit" class="botao primario pequeno"></button>'
      + '<button type="button" class="botao fantasma pequeno cancelar">Cancelar</button></div>';
    const texto = form.querySelector('textarea');
    const id = `coment-${turno.id}`;
    texto.id = id;
    texto.value = turno.comentario_erro || '';
    form.querySelector('label').htmlFor = id;
    form.querySelector('.primario').textContent = turno.errada ? 'Salvar' : 'Marcar como errada';
    const entrada = form.querySelector('input[type=file]');
    entrada.accept = ANEXO_EXTENSOES.join(',');
    const listaNovos = form.querySelector('.anexos-novos');
    const erro = form.querySelector('.anexo-erro');

    function desenharNovos() {
      listaNovos.innerHTML = '';
      novos.forEach((f, i) => {
        const li = document.createElement('li');
        const nome = document.createElement('span');
        nome.textContent = f.name;
        const tam = document.createElement('span');
        tam.className = 'discreto';
        tam.textContent = tamanho(f.size);
        const tirar = botaoPequeno('Tirar', () => { novos.splice(i, 1); desenharNovos(); });
        tirar.title = `Tirar ${f.name}`;
        li.append(nome, tam, tirar);
        listaNovos.appendChild(li);
      });
    }

    function incluir(arquivos) {
      erro.textContent = '';
      for (const f of arquivos) {
        const ext = (f.name.match(/\.[^.]+$/) || [''])[0].toLowerCase();
        if (!ANEXO_EXTENSOES.includes(ext)) { erro.textContent = `"${f.name}": tipo não aceito.`; continue; }
        if (f.size > ANEXO_LIMITE) { erro.textContent = `"${f.name}" passa de 10 MB.`; continue; }
        if (turno.anexos.length + novos.length >= ANEXO_MAX) { erro.textContent = `No máximo ${ANEXO_MAX} anexos por resposta.`; break; }
        novos.push(f);
      }
      desenharNovos();
    }

    form.querySelector('.anexar').addEventListener('click', () => entrada.click());
    entrada.addEventListener('change', () => { incluir([...entrada.files]); entrada.value = ''; });
    // print colado: vem como "image.png"; ganha nome com data e hora para o TI saber o que é
    form.addEventListener('paste', (ev) => {
      const imagens = [...(ev.clipboardData?.files || [])].filter((f) => f.type.startsWith('image/'));
      if (!imagens.length) return;
      ev.preventDefault();
      const d = new Date();
      const dois = (n) => String(n).padStart(2, '0');
      const carimbo = `${d.getFullYear()}${dois(d.getMonth() + 1)}${dois(d.getDate())}-${dois(d.getHours())}${dois(d.getMinutes())}${dois(d.getSeconds())}`;
      incluir(imagens.map((f, i) => new File([f], `print-${carimbo}${imagens.length > 1 ? `-${i + 1}` : ''}.${(f.type.split('/')[1] || 'png').replace('jpeg', 'jpg')}`, { type: f.type })));
    });
    form.addEventListener('dragover', (ev) => { ev.preventDefault(); form.classList.add('arrastando'); });
    form.addEventListener('dragleave', () => form.classList.remove('arrastando'));
    form.addEventListener('drop', (ev) => {
      ev.preventDefault();
      form.classList.remove('arrastando');
      incluir([...(ev.dataTransfer?.files || [])]);
    });
    form.querySelector('.cancelar').addEventListener('click', () => avaliacao(div, turno));
    form.addEventListener('submit', (ev) => {
      ev.preventDefault();
      enviarAvaliacao(div, turno, { errada: true, comentario: texto.value }, novos, form.querySelector('.primario'));
    });
    caixa.appendChild(form);
    if (turno.anexos.length) {
      const ja = document.createElement('p');
      ja.className = 'discreto';
      ja.textContent = 'Já anexados:';
      form.insertBefore(ja, listaNovos);
      const desenharJa = () => {
        form.querySelector('.anexos-errada')?.remove();
        ja.hidden = !turno.anexos.length;
        form.insertBefore(listaAnexos(turno, (anexos) => { turno.anexos = anexos; desenharJa(); }), listaNovos);
      };
      desenharJa();
    }
    texto.focus();
  }

  async function enviarAvaliacao(div, turno, corpo, arquivos, botao) {
    botao.disabled = true;
    try {
      let r;
      if (corpo.errada === false) {
        r = await api(`/api/turnos/${turno.id}/avaliacao`, { method: 'POST', body: JSON.stringify(corpo) });
      } else {
        const dados = new FormData();
        dados.append('errada', 'true');
        dados.append('comentario', corpo.comentario || '');
        arquivos.forEach((f) => dados.append('anexos', f, f.name));
        const textoBotao = botao.textContent;
        if (arquivos.length) botao.textContent = 'Enviando…';
        const resp = await fetch(`/api/turnos/${turno.id}/avaliacao`, { method: 'POST', body: dados, credentials: 'same-origin', headers: { 'X-CSRF-Token': csrf } });
        botao.textContent = textoBotao;
        if (resp.status === 401) { window.location.href = '/login'; return; }
        try { r = await resp.json(); } catch (e) { r = {}; }
        if (!resp.ok) throw new Error(resp.status === 413 ? 'Os anexos passam do tamanho permitido.' : (r.erro || `Erro ${resp.status}`));
      }
      avaliacao(div, { ...turno, errada: r.errada, comentario_erro: r.comentario_erro || '', anexos: r.anexos || [],
        correcao: r.correcao || null, correcao_em: r.correcao_em || null });
    } catch (e) {
      botao.disabled = false;
      if (e.message === 'sessão') return;
      const msg = div.querySelector('.anexo-erro');
      if (msg) msg.textContent = e.message; else alert(e.message);
    }
  }

  async function acompanhar(turnoId, div) {
    const minha = ++geracao;  // trocar de conversa invalida o acompanhamento anterior
    for (;;) {
      if (minha !== geracao) return;
      let turno;
      try {
        turno = await api(`/api/turnos/${turnoId}`);
      } catch (e) {
        if (e.message === 'sessão') return;
        if (e.status && e.status < 500) { preencher(div, { status: 'erro', resposta: e.message }); return; }
        await new Promise((r) => setTimeout(r, 3000));
        continue;
      }
      if (minha !== geracao) return;
      preencher(div, turno);
      rolarFim();
      if (turno.status !== 'andando') return;
      await new Promise((r) => setTimeout(r, 1000));
    }
  }

  // --- conversas ---
  async function carregarConversas() {
    const dados = await api(`/api/conversas?agente=${encodeURIComponent(agenteNome)}`);
    lista.innerHTML = '';
    el('sem-conversas').hidden = dados.conversas.length > 0;
    dados.conversas.forEach((c) => {
      const li = document.createElement('li');
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'conversa-link' + (c.id === conversaAtual ? ' ativa' : '');
      b.innerHTML = '<span class="titulo"></span><span class="quando"></span>';
      b.querySelector('.titulo').textContent = c.titulo;
      b.querySelector('.quando').textContent = quando(c.atualizada_em);
      b.disabled = ocupado && c.id !== conversaAtual;
      b.title = b.disabled ? 'Espere a resposta terminar' : c.titulo;  // o título longo é cortado com reticências
      b.addEventListener('click', () => { if (!ocupado) abrirConversa(c.id); fecharListaCelular(); });
      li.appendChild(b);
      lista.appendChild(li);
    });
    el('gasto-usuario').textContent = `Usou ${dolar(dados.gasto_mes)} de ${dolar(dados.limite)} no mês`;
  }

  function limparTela() {
    mensagens.querySelectorAll('.msg, .aviso-topo').forEach((n) => n.remove());
  }

  async function abrirConversa(id) {
    geracao += 1;
    conversaAtual = id;
    history.replaceState(null, '', id ? `#c=${id}` : location.pathname);
    limparTela();
    vazio.hidden = !!id;
    lista.querySelectorAll('.conversa-link').forEach((b) => b.classList.remove('ativa'));
    if (!id) { campo.focus(); carregarConversas(); return; }
    let dados;
    try {
      dados = await api(`/api/conversas/${id}`);
    } catch (e) {
      conversaAtual = null; vazio.hidden = false; history.replaceState(null, '', location.pathname); return;
    }
    dados.turnos.forEach((t) => {
      msgUsuario(t.pergunta);
      const div = msgAgente();
      preencher(div, t);
      if (t.status === 'andando') { ocupar(true); acompanhar(t.id, div).finally(() => ocupar(false)); }
    });
    carregarConversas();
    rolarFim();
  }

  function ocupar(sim) {
    ocupado = sim;
    enviar.disabled = sim;
    lista.querySelectorAll('.conversa-link:not(.ativa)').forEach((b) => { b.disabled = sim; });
    enviar.textContent = sim ? 'Aguarde…' : 'Perguntar';
  }

  async function perguntar(texto) {
    texto = texto.trim();
    if (!texto || ocupado) return;
    vazio.hidden = true;
    mensagens.querySelectorAll('.aviso-topo').forEach((n) => n.remove());
    msgUsuario(texto);
    const div = msgAgente();
    rolarFim();
    campo.value = '';
    ajustarAltura();
    ocupar(true);
    try {
      const r = await api('/api/perguntar', { method: 'POST', body: JSON.stringify({ pergunta: texto, conversa_id: conversaAtual, agente: agenteNome }) });
      if (conversaAtual !== r.conversa_id) {
        conversaAtual = r.conversa_id;
        history.replaceState(null, '', `#c=${r.conversa_id}`);
        carregarConversas();
      }
      await acompanhar(r.turno_id, div);
      carregarConversas();
    } catch (e) {
      if (e.message !== 'sessão') preencher(div, { status: 'erro', resposta: e.message });
    } finally {
      ocupar(false);
      campo.focus();
    }
  }

  // --- compositor ---
  function ajustarAltura() {
    campo.style.height = 'auto';
    campo.style.height = Math.min(campo.scrollHeight, 180) + 'px';
    campo.style.overflowY = campo.scrollHeight > 180 ? 'auto' : 'hidden';
  }
  campo.addEventListener('input', ajustarAltura);
  campo.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); perguntar(campo.value); }
  });
  el('compositor').addEventListener('submit', (ev) => { ev.preventDefault(); perguntar(campo.value); });
  // atalhos: os comuns enviam a pergunta; os "preencher" só põem o começo no campo para a pessoa completar
  document.querySelectorAll('.sugestao').forEach((b) => b.addEventListener('click', () => {
    if (b.dataset.preencher) preencherPergunta(b.dataset.preencher);
    else perguntar(b.textContent);
  }));
  el('nova-conversa').addEventListener('click', () => { if (!ocupado) abrirConversa(null); });

  // celular: lista de conversas abre por cima
  const historico = el('historico');
  const botaoLista = el('abrir-conversas');
  function fecharListaCelular() { historico.classList.remove('aberta'); botaoLista.setAttribute('aria-expanded', 'false'); }
  botaoLista.addEventListener('click', () => {
    const aberta = historico.classList.toggle('aberta');
    botaoLista.setAttribute('aria-expanded', aberta ? 'true' : 'false');
  });

  // --- aviso: uma pergunta que ficou sem consulta agora tem resposta (o TI resolveu o pedido) ---
  const CHAVE_PRONTA = 'painel-agentes:pergunta-pronta';
  const caixaAvisos = el('avisos-resolvidos');

  async function avisoVisto(id) {
    try { await api(`/api/avisos/${id}/visto`, { method: 'POST', body: '{}' }); } catch (e) { /* tenta de novo na próxima vez */ }
  }

  function preencherPergunta(texto) {
    if (ocupado) return;
    abrirConversa(null);
    campo.value = texto;
    ajustarAltura();
    campo.focus();
    campo.setSelectionRange(texto.length, texto.length);  // cursor no fim, pronto para completar
  }

  async function carregarAvisos() {
    let dados;
    try { dados = await api('/api/avisos'); } catch (e) { return; }
    caixaAvisos.innerHTML = '';
    dados.avisos.forEach((a) => {
      const li = document.createElement('li');
      li.className = 'aviso-resolvido';
      const icone = document.createElement('span');
      icone.className = 'icone-ok';
      icone.setAttribute('aria-hidden', 'true');
      icone.textContent = '✓';
      const texto = document.createElement('p');
      const q = document.createElement('strong');
      q.textContent = `“${a.pergunta}”`;
      const outro = a.agente !== agenteNome ? ` no agente ${a.titulo_agente}` : '';
      if (a.correcao) texto.append('O TI corrigiu a resposta que você marcou como errada na pergunta ', q, `. Pergunte de novo${outro} para ver a resposta certa.`);
      else texto.append('Sua pergunta ', q, ` agora tem resposta${outro}.`);
      const perguntar_ = document.createElement('button');
      perguntar_.type = 'button';
      perguntar_.className = 'botao pequeno primario';
      perguntar_.textContent = 'Perguntar de novo';
      perguntar_.addEventListener('click', async () => {
        if (ocupado && a.agente === agenteNome) return;  // espera a resposta atual; o aviso continua
        await avisoVisto(a.id);
        if (a.agente === agenteNome) { li.remove(); caixaAvisos.hidden = !caixaAvisos.children.length; preencherPergunta(a.pergunta); return; }
        try { sessionStorage.setItem(CHAVE_PRONTA, JSON.stringify({ agente: a.agente, pergunta: a.pergunta })); } catch (e) { /* sem sessionStorage */ }
        window.location.href = `/agente/${encodeURIComponent(a.agente)}`;
      });
      const fechar = document.createElement('button');
      fechar.type = 'button';
      fechar.className = 'botao fantasma pequeno';
      fechar.textContent = 'Dispensar';
      fechar.setAttribute('aria-label', `Dispensar o aviso da pergunta “${a.pergunta}”`);
      fechar.addEventListener('click', () => { avisoVisto(a.id); li.remove(); caixaAvisos.hidden = !caixaAvisos.children.length; campo.focus(); });
      li.append(icone, texto, perguntar_, fechar);
      caixaAvisos.appendChild(li);
    });
    caixaAvisos.hidden = !caixaAvisos.children.length;
  }

  // --- aviso para todos (publicado pelo admin): faixa no topo; fechar vale até sair um aviso novo ---
  const CHAVE_AVISO_FECHADO = 'painel-agentes:aviso-geral-fechado';
  async function carregarAvisoGeral() {
    const faixa = el('aviso-geral');
    let a;
    try { a = (await api('/api/aviso-geral')).aviso; } catch (e) { return; }
    let fechado = null;
    try { fechado = localStorage.getItem(CHAVE_AVISO_FECHADO); } catch (e) { /* sem localStorage */ }
    faixa.innerHTML = '';
    if (!a || String(a.id) === fechado) { faixa.hidden = true; return; }
    const atencao = a.nivel === 'atencao';
    faixa.className = `faixa-aviso faixa-${atencao ? 'atencao' : 'info'}`;
    const icone = document.createElement('span');
    icone.className = 'faixa-icone';
    icone.setAttribute('aria-hidden', 'true');
    icone.textContent = atencao ? '!' : 'i';
    const texto = document.createElement('p');
    const rotulo = document.createElement('strong');
    rotulo.textContent = atencao ? 'Atenção: ' : 'Aviso: ';
    texto.append(rotulo, a.texto);  // texto puro (append de string não interpreta HTML)
    const fechar = document.createElement('button');
    fechar.type = 'button';
    fechar.className = 'botao fantasma pequeno';
    fechar.textContent = '✕';
    fechar.setAttribute('aria-label', 'Fechar o aviso');
    fechar.addEventListener('click', () => {
      try { localStorage.setItem(CHAVE_AVISO_FECHADO, String(a.id)); } catch (e) { /* fecha só nesta página */ }
      faixa.hidden = true;
      campo.focus();
    });
    faixa.append(icone, texto, fechar);
    faixa.hidden = false;
    // some sozinho quando vence com a página aberta
    const vence = new Date(a.valido_ate.replace(' ', 'T')).getTime() - Date.now();
    if (vence > 0 && vence < 2 ** 31 - 1) setTimeout(() => { faixa.hidden = true; }, vence);
  }
  carregarAvisoGeral();

  const inicial = Number((location.hash.match(/c=(\d+)/) || [])[1]) || null;
  if (inicial) abrirConversa(inicial); else carregarConversas();
  campo.focus();
  carregarAvisos();
  // veio de "Perguntar de novo" num aviso de outro agente: a pergunta já fica escrita (a pessoa só confere e envia)
  try {
    const pronta = JSON.parse(sessionStorage.getItem(CHAVE_PRONTA) || 'null');
    sessionStorage.removeItem(CHAVE_PRONTA);
    if (pronta && pronta.agente === agenteNome && !inicial) { campo.value = pronta.pergunta; ajustarAltura(); }
  } catch (e) { /* sem sessionStorage */ }
})();
