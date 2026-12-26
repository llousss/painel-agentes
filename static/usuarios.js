// Aba Usuários da tela Uso e custos (só admin): criar, editar, liberar agentes, admin, senha provisória,
// desativar e remover. Cada ação grava na hora no usuarios.json e devolve a lista atualizada.
// Último acesso = último login ou última pergunta; ativo sem acesso há 30 dias ganha destaque e filtro.
(() => {
  'use strict';
  const csrf = document.querySelector('meta[name="csrf"]').content;
  const $ = (id) => document.getElementById(id);
  const dolar = (v) => 'US$ ' + Number(v || 0).toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const ALFABETO = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'; // sem 0/O, 1/l/I
  const DIAS_SEM_USO = 30;
  const DIA_MS = 24 * 60 * 60 * 1000;

  let estado = { usuarios: [], agentes: [], bases: [], eu: '', senha_min: 8, limite_usuario: 5 };
  let editando = null; // login em edição; null = criando
  let carregado = false;
  const marcados = new Set(); // logins marcados para ação em lote

  // --- abas ---
  const abas = [...document.querySelectorAll('.topo-abas .aba[role=tab]')];
  const NOME_ABA = Object.fromEntries(abas.map((a) => [a.id, a.id.replace(/^aba-/, '')]));
  const SEM_MES = ['usuarios', 'auditoria', 'configuracoes']; // abas que não dependem do mês do topo
  function mostrarAba(aba, foco) {
    abas.forEach((a) => {
      const ativa = a === aba;
      a.setAttribute('aria-selected', String(ativa));
      a.tabIndex = ativa ? 0 : -1;
      $(a.getAttribute('aria-controls')).hidden = !ativa;
    });
    if (foco) aba.focus();
    const usuarios = aba.id === 'aba-usuarios';
    window.EstadoUrl.mostrar(NOME_ABA[aba.id]);
    // o mês do topo vale para Gasto do mês e Análise; Usuários mostra sempre o mês atual
    const semMes = SEM_MES.includes(NOME_ABA[aba.id]);
    $('uso-periodo').hidden = semMes;
    $('barra-mes').hidden = semMes;
    document.dispatchEvent(new CustomEvent('uso:aba', { detail: NOME_ABA[aba.id] }));
    if (usuarios && !carregado) carregar();
  }
  abas.forEach((a, i) => {
    a.addEventListener('click', () => mostrarAba(a));
    a.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
      e.preventDefault();
      mostrarAba(abas[(i + (e.key === 'ArrowRight' ? 1 : abas.length - 1)) % abas.length], true);
    });
  });
  const inicial = window.EstadoUrl.ler('usuarios');
  $('filtro-usuarios').value = (inicial.get('q') || '').slice(0, 60);
  $('filtro-sem-uso').checked = inicial.get('sem_uso') === '1';
  if (window.EstadoUrl.aba() !== 'uso') mostrarAba($(`aba-${window.EstadoUrl.aba()}`));
  function gravarEndereco() {
    window.EstadoUrl.gravar('usuarios', { q: $('filtro-usuarios').value.trim(), sem_uso: $('filtro-sem-uso').checked });
  }

  // --- servidor ---
  async function chamar(url, corpo) {
    const resp = await fetch(url, {
      method: corpo === undefined ? 'GET' : 'POST',
      credentials: 'same-origin',
      headers: corpo === undefined ? {} : { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: corpo === undefined ? undefined : JSON.stringify(corpo),
    });
    if (resp.status === 401) { window.location.href = '/login'; throw new Error('Sessão expirada.'); }
    let dados = {};
    try { dados = await resp.json(); } catch (_) { /* resposta sem JSON */ }
    if (!resp.ok) throw new Error(dados.erro || `Erro ${resp.status}. Tente de novo.`);
    return dados;
  }

  function aplicar(dados) {
    estado = dados;
    carregado = true;
    [...marcados].forEach((l) => { if (!dados.usuarios.some((u) => u.login === l)) marcados.delete(l); });
    document.querySelectorAll('[data-senha-min]').forEach((el) => { el.textContent = dados.senha_min; });
    desenhar();
    if (dados.ok) avisar(dados.ok);
  }

  async function carregar() {
    try { aplicar(await chamar('/api/usuarios')); } catch (e) {
      const corpo = document.querySelector('#tab-gestao tbody');
      corpo.innerHTML = '<tr><td class="vazia" colspan="7"></td></tr>';
      corpo.querySelector('td').textContent = e.message;
    }
  }

  let avisoTempo;
  function avisar(texto) {
    const p = $('aviso-usuarios');
    p.textContent = texto;
    p.hidden = false;
    clearTimeout(avisoTempo);
    avisoTempo = setTimeout(() => { p.hidden = true; }, 6000);
  }

  // --- tabela ---
  function el(tag, classe, texto) {
    const e = document.createElement(tag);
    if (classe) e.className = classe;
    if (texto !== undefined) e.textContent = texto;
    return e;
  }

  // --- último acesso ---
  function data(texto) { return texto ? new Date(texto.replace(' ', 'T')) : null; }
  function diasDesde(texto) {
    const t = data(texto);
    if (!t) return null;
    const hoje = new Date();
    const meia = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
    return Math.round((meia(hoje) - meia(t)) / DIA_MS);
  }
  // ativo que nunca entrou conta como sem uso só depois de 30 dias de cadastro (não marca quem acabou de ser criado);
  // cadastro antigo, sem data de criação e sem nenhum acesso, conta como sem uso
  function semUso(u) {
    if (!u.ativo) return false;
    const referencia = u.ultimo_acesso || u.criado_em;
    if (!referencia) return true;
    const dias = diasDesde(referencia);
    return dias !== null && dias >= DIAS_SEM_USO;
  }
  function textoAcesso(u) {
    if (!u.ultimo_acesso) return 'nunca entrou';
    const dias = diasDesde(u.ultimo_acesso);
    const hora = u.ultimo_acesso.slice(11, 16);
    if (dias === 0) return `hoje ${hora}`;
    if (dias === 1) return `ontem ${hora}`;
    if (dias < 7) return `há ${dias} dias`;
    return `${u.ultimo_acesso.slice(8, 10)}/${u.ultimo_acesso.slice(5, 7)}/${u.ultimo_acesso.slice(0, 4)}`;
  }

  function desenhar() {
    const filtro = $('filtro-usuarios').value.trim().toLowerCase();
    const soSemUso = $('filtro-sem-uso').checked;
    gravarEndereco();
    const parados = estado.usuarios.filter(semUso);
    $('n-sem-uso').textContent = parados.length || '';
    const lista = estado.usuarios
      .filter((u) => !filtro || u.login.includes(filtro) || (u.nome || '').toLowerCase().includes(filtro))
      .filter((u) => !soSemUso || semUso(u))
      .sort((a, b) => (b.ativo - a.ativo) || (a.nome || a.login).localeCompare(b.nome || b.login, 'pt-BR'));
    const ativos = estado.usuarios.filter((u) => u.ativo).length;
    $('contagem-usuarios').textContent = `${ativos} ativo(s) de ${estado.usuarios.length}`;
    const corpo = document.querySelector('#tab-gestao tbody');
    corpo.innerHTML = '';
    if (!lista.length) {
      const tr = el('tr');
      const td = el('td', 'vazia', soSemUso ? (filtro ? 'Ninguém com esse nome sem acesso há 30 dias.' : `Todos os ativos entraram nos últimos ${DIAS_SEM_USO} dias.`)
        : filtro ? 'Ninguém com esse nome ou login.' : 'Nenhum usuário.');
      td.colSpan = 7;
      tr.appendChild(td);
      corpo.appendChild(tr);
      visiveis = [];
      desenharLote();
      return;
    }
    visiveis = lista.map((u) => u.login);
    lista.forEach((u) => {
      const tr = el('tr', u.ativo ? '' : 'inativo');
      const tdMarcar = el('td', 'col-marcar');
      const caixa = el('input');
      caixa.type = 'checkbox';
      caixa.checked = marcados.has(u.login);
      caixa.setAttribute('aria-label', `Marcar ${u.nome || u.login}`);
      caixa.addEventListener('change', () => {
        if (caixa.checked) marcados.add(u.login); else marcados.delete(u.login);
        tr.classList.toggle('marcada', caixa.checked);
        desenharLote();
      });
      if (caixa.checked) tr.classList.add('marcada');
      tdMarcar.appendChild(caixa);
      tr.appendChild(tdMarcar);
      const pessoa = el('td');
      const nome = el('div', 'pessoa-nome');
      if (u.online) {
        const ponto = el('span', 'ponto-online');
        ponto.title = 'Usando o painel agora';
        ponto.setAttribute('aria-label', 'online agora');
        nome.appendChild(ponto);
      }
      nome.appendChild(el('strong', '', u.nome || u.login));
      if (u.login === estado.eu) nome.appendChild(el('span', 'discreto pequeno-texto', ' (você)'));
      pessoa.appendChild(nome);
      const marcas = el('div', 'marcas');
      marcas.appendChild(el('span', 'discreto pequeno-texto', u.login));
      if (u.admin) marcas.appendChild(el('span', 'selo selo-admin', 'Admin'));
      if (!u.ativo) marcas.appendChild(el('span', 'selo selo-inativo', 'Desativado'));
      if (u.trocar_senha) marcas.appendChild(el('span', 'selo selo-aviso', 'Senha provisória'));
      pessoa.appendChild(marcas);
      tr.appendChild(pessoa);

      const ags = el('td');
      const usados = estado.agentes.filter((a) => u.acesso[a.nome]);
      if (!usados.length) ags.appendChild(el('span', 'discreto', 'Nenhum'));
      usados.forEach((a) => ags.appendChild(el('span', 'chip', a.titulo)));
      if ((estado.bases || []).length > 1 && u.bases) {
        const nomes = estado.bases.filter((b) => u.bases[b.nome]).map((b) => b.titulo + (b.nome === u.base ? ' (padrão)' : ''));
        ags.appendChild(el('span', 'discreto bases-linha', 'Bases: ' + nomes.join(', ')));
      }
      tr.appendChild(ags);

      const acesso = el('td', 'celula-acesso');
      acesso.appendChild(el('span', u.ultimo_acesso ? '' : 'discreto', textoAcesso(u)));
      if (u.ultimo_acesso) acesso.title = `Último login ou pergunta: ${u.ultimo_acesso.slice(8, 10)}/${u.ultimo_acesso.slice(5, 7)}/${u.ultimo_acesso.slice(0, 4)} ${u.ultimo_acesso.slice(11, 16)}`;
      if (semUso(u)) {
        acesso.appendChild(el('br'));
        acesso.appendChild(el('span', 'selo selo-aviso', `Sem acesso há ${DIAS_SEM_USO}+ dias`));
      }
      tr.appendChild(acesso);

      tr.appendChild(el('td', 'num', Number(u.perguntas).toLocaleString('pt-BR')));
      const gasto = el('td', 'celula-gasto');
      gasto.appendChild(el('span', 'num-gasto', dolar(u.custo)));
      const limite = typeof u.limite === 'number' ? u.limite : estado.limite_usuario;
      const fracao = limite > 0 ? u.custo / limite : 1;
      const barra = el('div', 'barra');
      if (fracao >= 1) barra.classList.add('perigo'); else if (fracao >= 0.8) barra.classList.add('aviso');
      const cheio = el('span');
      cheio.style.width = `${Math.min(100, Math.round(fracao * 100))}%`;
      barra.appendChild(cheio);
      barra.setAttribute('role', 'img');
      barra.setAttribute('aria-label', `${Math.round(fracao * 100)}% do limite de ${dolar(limite)}`);
      gasto.appendChild(barra);
      const sub = el('span', 'discreto pequeno-texto limite-sub',
        `${Math.round(fracao * 100)}% de ${dolar(limite)}${u.limite_proprio !== null && u.limite_proprio !== undefined ? ' (próprio)' : ''}`);
      gasto.appendChild(sub);
      if (fracao >= 1) gasto.appendChild(el('span', 'selo selo-perigo', 'Limite atingido'));
      else if (fracao >= 0.8) gasto.appendChild(el('span', 'selo selo-aviso', 'Perto do limite'));
      tr.appendChild(gasto);

      const acoes = el('td', 'num');
      const editar = el('button', 'botao pequeno', 'Editar');
      editar.type = 'button';
      editar.setAttribute('aria-label', `Editar ${u.nome || u.login}`);
      editar.addEventListener('click', () => abrir(u.login));
      acoes.appendChild(editar);
      tr.appendChild(acoes);
      corpo.appendChild(tr);
    });
    desenharLote();
  }
  $('filtro-usuarios').addEventListener('input', desenhar);
  $('filtro-sem-uso').addEventListener('change', desenhar);

  // --- ações em lote ---
  let visiveis = [];
  const nomeDe = (login) => { const u = estado.usuarios.find((x) => x.login === login); return u ? (u.nome || u.login) : login; };
  function desenharLote() {
    const n = marcados.size;
    $('barra-lote').hidden = !n;
    $('lote-contagem').textContent = n === 1 ? '1 pessoa marcada' : `${n} pessoas marcadas`;
    const todos = $('marcar-todos');
    const nVis = visiveis.filter((l) => marcados.has(l)).length;
    todos.checked = !!visiveis.length && nVis === visiveis.length;
    todos.indeterminate = nVis > 0 && nVis < visiveis.length;
    const sel = $('lote-agente');
    if (sel.options.length !== estado.agentes.length) {
      sel.innerHTML = '';
      estado.agentes.forEach((a) => { const o = el('option', '', a.titulo); o.value = a.nome; sel.appendChild(o); });
    }
    sel.hidden = $('lote-acao').value === 'desativar';
  }
  $('marcar-todos').addEventListener('change', () => {
    visiveis.forEach((l) => { if ($('marcar-todos').checked) marcados.add(l); else marcados.delete(l); });
    desenhar();
  });
  $('lote-acao').addEventListener('change', desenharLote);
  $('lote-limpar').addEventListener('click', () => { marcados.clear(); desenhar(); });

  const dlgLote = $('dlg-lote');
  let pedidoLote = null;
  $('lote-revisar').addEventListener('click', () => {
    const acao = $('lote-acao').value;
    const agenteSel = estado.agentes.find((a) => a.nome === $('lote-agente').value);
    const logins = [...marcados];
    const lista = $('lote-lista');
    lista.innerHTML = '';
    $('lote-erro').hidden = true;
    let afetados = logins;
    if (acao === 'desativar' && logins.includes(estado.eu)) {
      $('lote-erro').textContent = 'Você está na seleção. Desmarque o seu nome: você não pode se desativar.';
      $('lote-erro').hidden = false;
      $('lote-aplicar').disabled = true;
    } else {
      $('lote-aplicar').disabled = false;
    }
    if (acao === 'desativar') afetados = logins.filter((l) => estado.usuarios.find((u) => u.login === l)?.ativo);
    const verbo = { desativar: 'Desativar', liberar: `Liberar o agente ${agenteSel?.titulo} para`, tirar: `Tirar o agente ${agenteSel?.titulo} de` }[acao];
    $('lote-titulo').textContent = acao === 'desativar' ? 'Desativar pessoas' : acao === 'liberar' ? 'Liberar agente' : 'Tirar agente';
    $('lote-texto').textContent = `${verbo} ${logins.length === 1 ? 'esta pessoa' : `estas ${logins.length} pessoas`}?`
      + (acao === 'desativar' ? ' Elas saem na hora e não entram mais; o histórico fica.' : '');
    logins.forEach((l) => {
      const li = el('li');
      li.appendChild(el('strong', '', nomeDe(l)));
      li.appendChild(el('span', 'discreto pequeno-texto', ` ${l}`));
      if (acao === 'desativar' && !afetados.includes(l)) li.appendChild(el('span', 'discreto pequeno-texto', ' · já desativada'));
      if (l === estado.eu) li.appendChild(el('span', 'selo selo-perigo', 'você'));
      lista.appendChild(li);
    });
    pedidoLote = { logins, acao, agente: agenteSel?.nome };
    dlgLote.showModal();
    $('lote-cancelar').focus();
  });
  $('lote-cancelar').addEventListener('click', () => dlgLote.close());
  $('form-lote').addEventListener('submit', async (e) => {
    e.preventDefault();
    $('lote-aplicar').disabled = true;
    try {
      aplicar(await chamar('/api/usuarios/lote', pedidoLote));
      marcados.clear();
      desenhar();
      dlgLote.close();
    } catch (err) {
      $('lote-erro').textContent = err.message;
      $('lote-erro').hidden = false;
    } finally {
      $('lote-aplicar').disabled = false;
    }
  });

  // --- senha provisória ---
  function gerarSenha() {
    const n = 12;
    const saida = [];
    const bytes = new Uint8Array(1);
    const teto = 256 - (256 % ALFABETO.length); // descarta o resto para não favorecer letras
    while (saida.length < n) {
      crypto.getRandomValues(bytes);
      if (bytes[0] < teto) saida.push(ALFABETO[bytes[0] % ALFABETO.length]);
    }
    return saida.join('');
  }
  document.querySelectorAll('[data-gerar]').forEach((b) => b.addEventListener('click', () => {
    const campo = $(b.dataset.gerar);
    campo.value = gerarSenha();
    campo.focus();
    campo.select();
  }));
  document.querySelectorAll('[data-copiar]').forEach((b) => b.addEventListener('click', async () => {
    const campo = $(b.dataset.copiar);
    if (!campo.value) return;
    try {
      await navigator.clipboard.writeText(campo.value);
      b.textContent = 'Copiada';
    } catch (_) {
      campo.select(); // sem permissão de área de transferência (HTTP na rede): fica selecionada para Ctrl+C
      b.textContent = 'Ctrl+C';
    }
    setTimeout(() => { b.textContent = 'Copiar'; }, 1800);
  }));

  // --- diálogo ---
  const dlg = $('dlg-usuario');
  const form = $('form-usuario');

  function erro(texto) {
    const p = $('dlg-erro');
    p.className = 'login-erro';
    p.textContent = texto || '';
    p.hidden = !texto;
  }

  function ocupado(sim) {
    form.querySelectorAll('button, input').forEach((b) => {
      if (sim) { b.dataset.estava = b.disabled ? '1' : ''; b.disabled = true; } else { b.disabled = b.dataset.estava === '1'; }
    });
  }

  function montarAgentes(u) {
    const caixa = $('u-agentes');
    caixa.innerHTML = '';
    estado.agentes.forEach((a) => {
      const rotulo = el('label', 'marcar');
      const caixinha = el('input');
      caixinha.type = 'checkbox';
      caixinha.value = a.nome;
      caixinha.checked = u ? !!u.acesso[a.nome] : !a.restrito;
      const texto = el('span');
      texto.appendChild(el('strong', '', a.titulo));
      texto.appendChild(el('br'));
      texto.appendChild(el('span', 'discreto pequeno-texto', a.restrito ? 'Restrito: só para quem for liberado' : 'Aberto a todos por padrão'));
      rotulo.append(caixinha, texto);
      caixa.appendChild(rotulo);
    });
  }

  // Bases do ERP: uma linha por base, com "pode consultar" e "padrão". A primeira é de todos.
  function montarBases(u) {
    const caixa = $('u-bases');
    caixa.innerHTML = '';
    const lista = estado.bases || [];
    $('grupo-bases').hidden = lista.length < 2;
    lista.forEach((b) => {
      const linha = el('div', 'linha-base');
      const rotulo = el('label', 'marcar');
      const caixinha = el('input');
      caixinha.type = 'checkbox';
      caixinha.value = b.nome;
      caixinha.checked = b.todos || !!(u && u.bases && u.bases[b.nome]) || (!u && $('u-admin').checked);
      caixinha.disabled = b.todos;
      const texto = el('span');
      texto.appendChild(el('strong', '', b.titulo));
      texto.appendChild(el('br'));
      texto.appendChild(el('span', 'discreto pequeno-texto', b.todos ? 'Todos consultam' : 'Só para quem for liberado'));
      rotulo.append(caixinha, texto);
      const padrao = el('label', 'base-padrao');
      const radio = el('input');
      radio.type = 'radio';
      radio.name = 'u-base';
      radio.value = b.nome;
      radio.checked = u ? u.base === b.nome : b.todos;
      radio.disabled = !caixinha.checked;
      padrao.append(radio, el('span', '', 'padrão'));
      caixinha.addEventListener('change', () => {
        radio.disabled = !caixinha.checked;
        if (!caixinha.checked && radio.checked) caixa.querySelector('input[type=radio]').checked = true;
      });
      linha.append(rotulo, padrao);
      caixa.appendChild(linha);
    });
  }

  function basesMarcadas() {
    if ((estado.bases || []).length < 2) return {};
    const marcadas = {};
    $('u-bases').querySelectorAll('input[type=checkbox]').forEach((c) => { marcadas[c.value] = c.checked; });
    const padrao = $('u-bases').querySelector('input[type=radio]:checked');
    return { bases: marcadas, base: padrao ? padrao.value : estado.bases[0].nome };
  }

  function acessoMarcado() {
    const acesso = {};
    $('u-agentes').querySelectorAll('input[type=checkbox]').forEach((c) => { acesso[c.value] = c.checked; });
    return acesso;
  }

  // Dar admin (a quem não é) ou trocar a senha de um admin pede a senha de quem está fazendo.
  function precisaConfirmar() {
    const u = editando && estado.usuarios.find((x) => x.login === editando);
    return ($('u-admin').checked && !(u && u.admin)) || (!!u && u.admin && !$('linha-redefinir').hidden);
  }
  function atualizarConfirmar() { $('campo-confirmar').hidden = !precisaConfirmar(); }
  const comConfirmacao = (corpo) => (precisaConfirmar() ? { ...corpo, senha_admin: $('u-senha-admin').value } : corpo);

  // Marcar admin já marca os agentes restritos (o admin usa todos, a não ser que você desmarque um).
  $('u-admin').addEventListener('change', () => {
    atualizarConfirmar();
    if (!$('u-admin').checked) return;
    $('u-agentes').querySelectorAll('input[type=checkbox]').forEach((c) => {
      if (estado.agentes.find((a) => a.nome === c.value)?.restrito) c.checked = true;
    });
  });

  function abrir(login) {
    editando = login || null;
    const u = estado.usuarios.find((x) => x.login === login);
    const proprio = !!u && u.login === estado.eu;
    form.reset();
    erro('');
    $('dlg-titulo').textContent = u ? (u.nome || u.login) : 'Novo usuário';
    $('dlg-sub').textContent = u
      ? `${u.login} · criado em ${u.criado_em ? u.criado_em.slice(8, 10) + '/' + u.criado_em.slice(5, 7) + '/' + u.criado_em.slice(0, 4) : '—'}`
        + ` · último acesso: ${textoAcesso(u)}`
        + (u.trocar_senha ? ' · ainda com senha provisória' : '')
      : 'A pessoa entra com a senha provisória e cria a dela.';
    $('campo-login').hidden = !!u;
    $('campo-senha-nova').hidden = !!u;
    $('u-nome').value = u ? u.nome || '' : '';
    $('u-admin').checked = !!(u && u.admin);
    $('u-admin').disabled = proprio && u.admin;
    $('u-admin-proprio').hidden = !(proprio && u.admin);
    montarAgentes(u);
    montarBases(u);
    $('u-limite').value = u && u.limite_proprio !== null && u.limite_proprio !== undefined ? String(u.limite_proprio).replace('.', ',') : '';
    $('u-limite').placeholder = `padrão: ${dolar(estado.limite_usuario)}`;
    $('campo-copiar').hidden = !!u;
    if (!u) {
      const sel = $('u-copiar');
      sel.length = 1;
      estado.usuarios.filter((x) => x.ativo).sort((a, b) => (a.nome || a.login).localeCompare(b.nome || b.login, 'pt-BR'))
        .forEach((x) => { const o = el('option', '', `${x.nome || x.login} (${x.login})`); o.value = x.login; sel.appendChild(o); });
    }
    $('zona-conta').hidden = !u;
    $('linha-redefinir').hidden = true;
    $('confirmar-remover').hidden = true;
    if (u) {
      $('abrir-senha').disabled = proprio;
      $('encerrar-sessoes').disabled = proprio;
      $('alternar-ativo').disabled = proprio;
      $('remover').disabled = proprio;
      $('conta-propria').hidden = !proprio;
      $('ativo-titulo').textContent = u.ativo ? 'Desativar' : 'Reativar';
      $('ativo-texto').textContent = u.ativo
        ? 'Sai na hora e não entra mais. Conversas e gasto ficam guardados.'
        : 'Volta a entrar com a mesma senha de antes.';
      $('alternar-ativo').textContent = u.ativo ? 'Desativar' : 'Reativar';
    }
    atualizarConfirmar();
    $('salvar-usuario').textContent = u ? 'Salvar' : 'Criar usuário';
    if (!u) $('u-senha').value = gerarSenha();
    if (!dlg.open) dlg.showModal();
    (u ? $('u-nome') : $('u-login')).focus();
  }

  function fechar() { dlg.close(); }
  dlg.querySelectorAll('[data-fechar]').forEach((b) => b.addEventListener('click', fechar));
  dlg.addEventListener('click', (e) => { if (e.target === dlg) fechar(); }); // clique fora

  async function executar(url, corpo, fecharDepois = true) {
    erro('');
    ocupado(true);
    try {
      const dados = await chamar(url, corpo);
      aplicar(dados);
      if (fecharDepois) fechar();
      return dados;
    } catch (e) {
      erro(e.message);
      return null;
    } finally {
      ocupado(false);
    }
  }

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const nome = $('u-nome').value.trim();
    if (editando) {
      const u = estado.usuarios.find((x) => x.login === editando);
      const corpo = { nome, acesso: acessoMarcado(), ...basesMarcadas(), limite: $('u-limite').value.trim() };
      if (!(u.login === estado.eu && u.admin)) corpo.admin = $('u-admin').checked;
      if (!nome) { erro('Escreva o nome.'); $('u-nome').focus(); return; }
      executar(`/api/usuarios/${encodeURIComponent(editando)}`, comConfirmacao(corpo));
      return;
    }
    const login = $('u-login').value.trim().toLowerCase();
    const senha = $('u-senha').value;
    if (!/^[a-z0-9._-]{2,30}$/.test(login)) { erro('Login: de 2 a 30 letras minúsculas, números, ponto, hífen ou sublinhado.'); $('u-login').focus(); return; }
    if (!nome) { erro('Escreva o nome.'); $('u-nome').focus(); return; }
    if (senha.length < estado.senha_min) { erro(`A senha provisória precisa de pelo menos ${estado.senha_min} caracteres.`); $('u-senha').focus(); return; }
    // O diálogo continua aberto, já na edição da pessoa nova, com a senha à vista para passar adiante.
    executar('/api/usuarios', comConfirmacao({ login, nome, senha, admin: $('u-admin').checked, acesso: acessoMarcado(), ...basesMarcadas(),
      limite: $('u-limite').value.trim(), copiar_de: $('u-copiar').value || undefined }), false)
      .then((ok) => { if (ok) { editando = login; abrirDeNovo(`Criado. Senha provisória: ${senha} — passe para a pessoa.`); } });
  });

  $('abrir-senha').addEventListener('click', () => {
    $('linha-redefinir').hidden = false;
    atualizarConfirmar();
    $('u-senha-nova').value = gerarSenha();
    $('u-senha-nova').focus();
    $('u-senha-nova').select();
  });
  $('salvar-senha').addEventListener('click', async () => {
    const senha = $('u-senha-nova').value;
    if (senha.length < estado.senha_min) { erro(`A senha provisória precisa de pelo menos ${estado.senha_min} caracteres.`); return; }
    const ok = await executar(`/api/usuarios/${encodeURIComponent(editando)}/senha`, comConfirmacao({ senha }), false);
    if (ok) {
      $('linha-redefinir').hidden = true;
      abrirDeNovo(`Senha provisória definida: ${senha}  — passe para a pessoa.`);
    }
  });

  // Depois de uma ação de conta o diálogo continua aberto, com os dados novos.
  function abrirDeNovo(mensagem) {
    const login = editando;
    if (!estado.usuarios.find((x) => x.login === login)) { fechar(); return; }
    abrir(login);
    if (mensagem) {
      const p = $('dlg-erro');
      p.hidden = false;
      p.className = 'aviso-ok senha-visivel';
      p.textContent = mensagem;
      $('salvar-usuario').focus();
    }
  }

  // Copiar acessos: marca os mesmos agentes e bases da pessoa escolhida (admin não).
  $('u-copiar').addEventListener('change', () => {
    const modelo = estado.usuarios.find((x) => x.login === $('u-copiar').value);
    if (!modelo) { montarAgentes(null); montarBases(null); return; }
    $('u-agentes').querySelectorAll('input[type=checkbox]').forEach((c) => { c.checked = !!modelo.acesso[c.value]; });
    $('u-bases').querySelectorAll('input[type=checkbox]').forEach((c) => {
      if (c.disabled) return;
      c.checked = (modelo.bases_extras || []).includes(c.value);
      c.dispatchEvent(new Event('change'));
    });
    const radio = $('u-bases').querySelector(`input[type=radio][value="${CSS.escape(modelo.base_cadastro || '')}"]`);
    if (radio && !radio.disabled) radio.checked = true;
  });

  $('encerrar-sessoes').addEventListener('click', async () => {
    if (await executar(`/api/usuarios/${encodeURIComponent(editando)}/encerrar-sessoes`, {}, false)) abrirDeNovo('Sessões encerradas. A pessoa precisa entrar de novo; a senha não mudou.');
  });

  $('alternar-ativo').addEventListener('click', async () => {
    const u = estado.usuarios.find((x) => x.login === editando);
    if (await executar(`/api/usuarios/${encodeURIComponent(editando)}`, { ativo: !u.ativo }, false)) abrirDeNovo();
  });

  $('remover').addEventListener('click', () => {
    const u = estado.usuarios.find((x) => x.login === editando);
    $('confirmar-texto').textContent = `Remover ${u.nome || u.login} (${u.login})? Não dá para desfazer. Se for só tirar o acesso, use Desativar.`;
    $('confirmar-remover').hidden = false;
    $('cancelar-remover').focus();
  });
  $('cancelar-remover').addEventListener('click', () => { $('confirmar-remover').hidden = true; $('remover').focus(); });
  $('confirmar-remover-botao').addEventListener('click', () => {
    executar(`/api/usuarios/${encodeURIComponent(editando)}/remover`, {});
  });

  $('novo-usuario').addEventListener('click', () => {
    if (!carregado) return;
    abrir(null);
  });
})();
