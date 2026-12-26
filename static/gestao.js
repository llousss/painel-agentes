// Abas Auditoria e Configurações da tela Uso e custos (só admin).
// Auditoria: histórico de ações dos admins (filtros por admin, ação, alvo e período) e "quem consultou" um termo
// nos parâmetros das consultas ao ERP (LGPD). Configurações: crédito, limite padrão e modelo por agente (pedem a
// senha do admin) e o aviso para todos (faixa no topo do chat). Tudo como texto (textContent), nunca HTML.
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const U = () => window.Uso;
  const el = (...a) => U().el(...a);
  const dolar = (v) => 'US$ ' + Number(v || 0).toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const dataHora = (t) => (t ? `${t.slice(8, 10)}/${t.slice(5, 7)}/${t.slice(0, 4)} ${t.slice(11, 16)}` : '—');

  const ACOES = {
    usuario_criar: 'Criou usuário', usuario_alterar: 'Alterou usuário', usuario_remover: 'Removeu usuário',
    usuario_ativar: 'Reativou', usuario_desativar: 'Desativou', usuario_senha_provisoria: 'Senha provisória',
    admin_dar: 'Deu admin', admin_tirar: 'Tirou admin', sessoes_encerrar: 'Encerrou sessões',
    agente_liberar: 'Liberou agente', agente_tirar: 'Tirou agente',
    pedido_alterar: 'Alterou pedido', pedido_juntar: 'Juntou pedidos', pedido_testar: 'Testou pedido',
    pedido_criar_atalho: 'Pedido de atalho', resposta_conferir: 'Conferiu resposta', resposta_desconferir: 'Desfez conferida',
    exportar_csv: 'Exportou CSV', config_alterar: 'Mudou configuração', auditoria_buscar: 'Buscou na auditoria',
    aviso_publicar: 'Publicou aviso', aviso_encerrar: 'Tirou aviso',
  };
  const CAMPOS = {
    credito_mensal_usd: 'Crédito do mês (US$)', limite_mensal_usuario_usd: 'Limite padrão por pessoa (US$)',
    limite_mensal_usd: 'limite', sem_agentes: 'agentes tirados', agentes: 'agentes liberados', bases: 'bases', base: 'base padrão',
  };
  const ORIGEM = { tela: 'definido aqui', ambiente: 'do .env', 'padrão': 'padrão do sistema' };

  let iniciado = { auditoria: false, configuracoes: false };
  document.addEventListener('uso:aba', (e) => {
    if (e.detail === 'auditoria' && !iniciado.auditoria) { iniciado.auditoria = true; iniciarAuditoria(); }
    if (e.detail === 'configuracoes' && !iniciado.configuracoes) { iniciado.configuracoes = true; carregarConfig(); carregarAviso(); }
  });
  // aba aberta pelo endereço antes deste arquivo carregar
  document.addEventListener('DOMContentLoaded', () => {
    const aba = window.EstadoUrl && window.EstadoUrl.aba();
    if (aba === 'auditoria' || aba === 'configuracoes') document.dispatchEvent(new CustomEvent('uso:aba', { detail: aba }));
  });

  function mostrarErro(id, texto) { const p = $(id); p.textContent = texto || ''; p.hidden = !texto; }

  // ===== Auditoria =====
  const segs = [$('seg-acoes'), $('seg-consultou')];
  function trocarSeg(seg, foco) {
    segs.forEach((s) => {
      const ativo = s === seg;
      s.setAttribute('aria-selected', String(ativo));
      s.tabIndex = ativo ? 0 : -1;
      $(s.getAttribute('aria-controls')).hidden = !ativo;
    });
    if (foco) seg.focus();
    gravarEndereco();
  }
  segs.forEach((s, i) => {
    s.addEventListener('click', () => trocarSeg(s));
    s.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
      e.preventDefault();
      trocarSeg(segs[(i + 1) % 2], true);
    });
  });

  const filtrosAcoes = ['acoes-admin', 'acoes-acao', 'acoes-alvo', 'acoes-inicio', 'acoes-fim'];
  function gravarEndereco() {
    window.EstadoUrl.gravar('auditoria', {
      ver: $('seg-consultou').getAttribute('aria-selected') === 'true' ? 'consultou' : '',
      admin: $('acoes-admin').value, acao: $('acoes-acao').value, alvo: $('acoes-alvo').value.trim(),
      de: $('acoes-inicio').value, ate: $('acoes-fim').value,
    });
  }

  async function iniciarAuditoria() {
    const ini = window.EstadoUrl.ler('auditoria');
    $('acoes-alvo').value = (ini.get('alvo') || '').slice(0, 60);
    $('acoes-inicio').value = ini.get('de') || '';
    $('acoes-fim').value = ini.get('ate') || '';
    if (ini.get('ver') === 'consultou') trocarSeg($('seg-consultou'));
    await carregarAcoes(false, ini);
    try {
      const op = await U().api('/api/admin/auditoria/opcoes');
      op.pessoas.forEach((p) => { const o = el('option', '', `${p.nome || p.login} (${p.login})`); o.value = p.login; $('aud-pessoa').appendChild(o); });
      op.consultas.forEach((c) => { const o = el('option', '', c.titulo); o.value = c.nome; $('aud-ferramenta').appendChild(o); });
    } catch (e) { mostrarErro('aud-erro', e.message); }
  }

  let ultimaAcao = null;
  let geracao = 0;
  async function carregarAcoes(mais, inicial) {
    const minha = ++geracao;
    const p = new URLSearchParams();
    const valores = {
      admin: inicial ? inicial.get('admin') || '' : $('acoes-admin').value,
      acao: inicial ? inicial.get('acao') || '' : $('acoes-acao').value,
      alvo: $('acoes-alvo').value.trim(), inicio: $('acoes-inicio').value, fim: $('acoes-fim').value,
    };
    Object.entries(valores).forEach(([k, v]) => { if (v) p.set(k, v); });
    if (mais && ultimaAcao) p.set('antes', ultimaAcao);
    mostrarErro('acoes-erro', '');
    let r;
    try { r = await U().api(`/api/admin/acoes?${p}`); } catch (e) { mostrarErro('acoes-erro', e.message); return; }
    if (minha !== geracao) return;
    preencherSelect($('acoes-admin'), r.admins.map((a) => [a, a]), valores.admin);
    preencherSelect($('acoes-acao'), r.tipos.map((t) => [t, ACOES[t] || t]), valores.acao);
    const corpo = document.querySelector('#tab-acoes tbody');
    if (!mais) corpo.innerHTML = '';
    if (!r.acoes.length && !mais) U().vazio(corpo, 5, Object.values(valores).some(Boolean) ? 'Nada com esses filtros.' : 'Nenhuma ação registrada ainda.');
    r.acoes.forEach((a) => {
      const tr = el('tr');
      tr.append(el('td', 'nao-quebra', dataHora(a.criado_em)), el('td', '', a.login || '—'));
      const tdAcao = el('td');
      tdAcao.appendChild(el('span', 'selo ' + classeAcao(a.acao), ACOES[a.acao] || a.acao));
      tr.append(tdAcao, el('td', 'nao-quebra', a.alvo || '—'), el('td', 'celula-detalhes', textoDetalhes(a.detalhes)));
      corpo.appendChild(tr);
    });
    if (r.acoes.length) ultimaAcao = r.acoes[r.acoes.length - 1].id;
    const mostradas = corpo.querySelectorAll('tr:not(.vazia-linha)').length;
    $('acoes-total').textContent = r.total ? `${r.total.toLocaleString('pt-BR')} ação(ões)${r.total > mostradas ? ` · mostrando ${mostradas}` : ''}` : '';
    $('acoes-mais').hidden = !r.mais;
    $('acoes-limpar').hidden = !Object.values(valores).some(Boolean);
    gravarEndereco();
  }
  function classeAcao(acao) {
    if (/remover|desativar|tirar|encerrar/.test(acao)) return 'selo-perigo';
    if (/admin_dar|senha|config|auditoria/.test(acao)) return 'selo-aviso';
    return 'selo-neutro';
  }
  function valorTexto(v) {
    if (v === null || v === undefined || v === '') return '—';
    if (Array.isArray(v)) return v.length ? v.join(', ') : 'nenhum';
    if (typeof v === 'object') return JSON.stringify(v);
    if (typeof v === 'boolean') return v ? 'sim' : 'não';
    return String(v);
  }
  function textoDetalhes(d) {
    const partes = [];
    Object.entries(d || {}).forEach(([k, v]) => {
      const nome = CAMPOS[k] || k.replace(/_/g, ' ');
      if (v && typeof v === 'object' && !Array.isArray(v) && 'de' in v && 'para' in v) {
        partes.push(`${nome}: ${valorTexto(v.de)} → ${valorTexto(v.para)}`);
      } else if (k === 'antes' || k === 'depois') {
        if (k === 'antes') partes.push(`${valorTexto(d.antes)} → ${valorTexto(d.depois)}`);
      } else if (k === 'membros') {
        partes.push(`${v.length} pergunta(s)`);
      } else {
        partes.push(`${nome}: ${valorTexto(v)}`);
      }
    });
    return partes.join(' · ') || '—';
  }
  function preencherSelect(sel, pares, valor) {
    const primeiro = sel.options[0];
    sel.innerHTML = '';
    sel.appendChild(primeiro);
    pares.forEach(([v, t]) => { const o = el('option', '', t); o.value = v; sel.appendChild(o); });
    sel.value = pares.some(([v]) => v === valor) ? valor : '';
  }
  let espera;
  filtrosAcoes.forEach((id) => $(id).addEventListener(id === 'acoes-alvo' ? 'input' : 'change', () => {
    clearTimeout(espera);
    espera = setTimeout(() => carregarAcoes(false), id === 'acoes-alvo' ? 300 : 0);
  }));
  $('form-acoes').addEventListener('submit', (e) => e.preventDefault());
  $('acoes-mais').addEventListener('click', () => carregarAcoes(true));
  $('acoes-limpar').addEventListener('click', () => {
    filtrosAcoes.forEach((id) => { $(id).value = ''; });
    carregarAcoes(false);
  });

  // --- quem consultou ---
  $('form-consultou').addEventListener('submit', async (e) => {
    e.preventDefault();
    const termo = $('aud-termo').value.trim();
    mostrarErro('aud-erro', '');
    if (termo.replace(/[^0-9a-z]/gi, '').length < 3) { mostrarErro('aud-erro', 'Escreva pelo menos 3 letras ou números.'); $('aud-termo').focus(); return; }
    const p = new URLSearchParams({ termo });
    [['inicio', 'aud-inicio'], ['fim', 'aud-fim'], ['pessoa', 'aud-pessoa'], ['ferramenta', 'aud-ferramenta']]
      .forEach(([k, id]) => { if ($(id).value) p.set(k, $(id).value); });
    const botao = e.submitter || $('form-consultou').querySelector('button[type=submit]');
    botao.disabled = true;
    try {
      const r = await U().api(`/api/admin/auditoria?${p}`);
      desenharConsultou(r);
    } catch (err) {
      mostrarErro('aud-erro', err.message);
    } finally {
      botao.disabled = false;
    }
  });
  function desenharConsultou(r) {
    const tab = $('tab-consultou');
    const corpo = tab.querySelector('tbody');
    corpo.innerHTML = '';
    tab.hidden = false;
    const periodo = `${r.inicio.split('-').reverse().join('/')} a ${r.fim.split('-').reverse().join('/')}`;
    $('aud-total').textContent = r.total
      ? `${r.total.toLocaleString('pt-BR')} consulta(s) com “${r.termo}” de ${periodo}${r.total > r.resultados.length ? ` · mostrando as ${r.resultados.length} mais recentes` : ''}.`
      : `Ninguém consultou “${r.termo}” de ${periodo}.`;
    if (!r.resultados.length) { tab.hidden = true; return; }
    r.resultados.forEach((x) => {
      const tr = el('tr');
      tr.append(el('td', 'nao-quebra', dataHora(x.criado_em)));
      const pessoa = el('td');
      pessoa.append(el('strong', '', x.nome), el('span', 'celula-sub', x.login));
      tr.append(pessoa, el('td', '', x.agente ? U().nomeAgente(x.agente) : '—'));
      const consulta = el('td');
      consulta.appendChild(el('span', '', x.consulta || x.ferramenta));
      if (!x.ok) consulta.appendChild(U().selo('Falhou', 'perigo'));
      tr.append(consulta, el('td', 'celula-detalhes', Object.entries(x.entrada || {}).map(([k, v]) => `${k}: ${valorTexto(v)}`).join(' · ')));
      const ver = el('td', 'num');
      if (x.turno_id) {
        const b = el('button', 'botao pequeno', 'Ver pergunta');
        b.type = 'button';
        b.setAttribute('aria-label', `Ver a pergunta de ${x.nome} em ${dataHora(x.criado_em)}`);
        b.addEventListener('click', () => U().abrirTurno(x.turno_id, b));
        ver.appendChild(b);
      }
      tr.appendChild(ver);
      corpo.appendChild(tr);
    });
  }

  // ===== Configurações =====
  let config = null;
  async function carregarConfig() {
    try { desenharConfig(await U().api('/api/admin/config')); } catch (e) { mostrarErro('config-erro', e.message); }
  }
  function origemTexto(item) {
    const base = ORIGEM[item.origem] || item.origem;
    if (item.origem !== 'tela') return base;
    const sem = typeof item.sem_tela === 'number' ? dolar(item.sem_tela) : item.sem_tela;
    return `${base} · sem ele: ${sem} (${ORIGEM[item.sem_tela_origem] || item.sem_tela_origem})`;
  }
  function selo(item) {
    return U().selo(item.origem === 'tela' ? 'Definido aqui' : item.origem === 'ambiente' ? '.env' : 'Padrão', item.origem === 'tela' ? 'ok' : '');
  }
  function desenharConfig(r) {
    config = r;
    const nums = $('config-numeros');
    nums.innerHTML = '';
    Object.entries(r.numeros).forEach(([chave, item]) => {
      const campo = el('div', 'campo');
      const id = `cfg-${chave}`;
      const rotulo = el('label', '', CAMPOS[chave] || chave);
      rotulo.htmlFor = id;
      const linha = el('div', 'config-linha');
      const input = el('input');
      input.id = id;
      input.dataset.chave = chave;
      input.inputMode = 'decimal';
      input.autocomplete = 'off';
      input.maxLength = 9;
      input.value = item.origem === 'tela' ? String(item.valor).replace('.', ',') : '';
      input.placeholder = `${String(item.sem_tela).replace('.', ',')} (${item.sem_tela_origem === 'ambiente' ? '.env' : 'padrão'})`;
      linha.append(input, selo(item));
      campo.append(rotulo, linha, el('span', 'dica-campo', `Em uso: ${dolar(item.valor)} — ${origemTexto(item)}. Entre ${dolar(item.minimo)} e ${dolar(item.maximo)}.`));
      nums.appendChild(campo);
    });
    const mods = $('config-modelos');
    mods.innerHTML = '';
    Object.entries(r.modelos).forEach(([agente, item]) => {
      const campo = el('div', 'campo');
      const id = `cfg-modelo-${agente}`;
      const rotulo = el('label', '', (r.titulos || {})[agente] || agente);
      rotulo.htmlFor = id;
      const linha = el('div', 'config-linha');
      const sel = el('select');
      sel.id = id;
      sel.dataset.agente = agente;
      const padrao = el('option', '', `${item.sem_tela} (${item.sem_tela_origem === 'ambiente' ? '.env' : 'padrão'})`);
      padrao.value = '';
      sel.appendChild(padrao);
      r.modelos_validos.forEach((m) => { const o = el('option', '', m); o.value = m; sel.appendChild(o); });
      sel.value = item.origem === 'tela' ? item.valor : '';
      linha.append(sel, selo(item));
      campo.append(rotulo, linha, el('span', 'dica-campo', `Em uso: ${item.valor} — ${origemTexto(item)}.`));
      mods.appendChild(campo);
    });
  }
  $('form-config').addEventListener('submit', async (e) => {
    e.preventDefault();
    mostrarErro('config-erro', '');
    if (!config) return;
    const corpo = { modelos: {} };
    $('config-numeros').querySelectorAll('input').forEach((i) => { corpo[i.dataset.chave] = i.value.trim().replace(',', '.'); });
    $('config-modelos').querySelectorAll('select').forEach((s) => { corpo.modelos[s.dataset.agente] = s.value; });
    corpo.senha_admin = $('config-senha').value;
    if (!corpo.senha_admin) { mostrarErro('config-erro', 'Confirme com a sua senha.'); $('config-senha').focus(); return; }
    $('config-salvar').disabled = true;
    try {
      const r = await U().api('/api/admin/config', corpo);
      desenharConfig(r);
      $('config-senha').value = '';
      const p = $('config-erro');
      p.className = 'aviso-ok';
      p.textContent = r.ok;
      p.hidden = false;
      setTimeout(() => { p.hidden = true; p.className = 'login-erro'; }, 6000);
      U().recarregar();
    } catch (err) {
      $('config-erro').className = 'login-erro';
      mostrarErro('config-erro', err.message);
    } finally {
      $('config-salvar').disabled = false;
    }
  });

  // --- aviso para todos ---
  async function carregarAviso() {
    try { desenharAviso((await U().api('/api/admin/aviso')).aviso); } catch (e) { mostrarErro('aviso-erro', e.message); }
    if (!$('aviso-ate').value) {
      const d = new Date(Date.now() + 24 * 3600 * 1000);
      const dois = (n) => String(n).padStart(2, '0');
      $('aviso-ate').value = `${d.getFullYear()}-${dois(d.getMonth() + 1)}-${dois(d.getDate())}T18:00`;
    }
  }
  function desenharAviso(a) {
    const caixa = $('aviso-atual');
    caixa.innerHTML = '';
    caixa.hidden = !a;
    if (!a) return;
    caixa.className = `aviso-atual faixa-aviso faixa-${a.nivel === 'atencao' ? 'atencao' : 'info'}`;
    const topo = el('div', 'aviso-atual-topo');
    topo.append(el('strong', '', a.vencido ? 'Aviso vencido (não aparece mais)' : 'Aviso no ar'),
      el('span', 'discreto pequeno-texto', ` · ${a.nivel === 'atencao' ? 'Atenção' : 'Informação'} · até ${dataHora(a.valido_ate)} · por ${a.criado_por}`));
    const tirar = el('button', 'botao pequeno', a.vencido ? 'Limpar' : 'Tirar do ar');
    tirar.type = 'button';
    tirar.addEventListener('click', async () => {
      tirar.disabled = true;
      try { desenharAviso((await U().api('/api/admin/aviso/encerrar', {})).aviso); } catch (e) { mostrarErro('aviso-erro', e.message); tirar.disabled = false; }
    });
    topo.appendChild(tirar);
    caixa.append(topo, el('p', 'aviso-atual-texto', a.texto));
  }
  $('aviso-texto').addEventListener('input', () => {
    const n = $('aviso-texto').value.length;
    $('aviso-conta').textContent = `${n} de 280 caracteres. Só texto (sem links nem formatação).`;
  });
  $('form-aviso').addEventListener('submit', async (e) => {
    e.preventDefault();
    mostrarErro('aviso-erro', '');
    const texto = $('aviso-texto').value.trim();
    if (!texto) { mostrarErro('aviso-erro', 'Escreva o aviso.'); $('aviso-texto').focus(); return; }
    const nivel = document.querySelector('input[name="aviso-nivel"]:checked').value;
    $('aviso-publicar').disabled = true;
    try {
      const r = await U().api('/api/admin/aviso', { texto, nivel, valido_ate: $('aviso-ate').value });
      desenharAviso(r.aviso);
      $('aviso-texto').value = '';
    } catch (err) {
      mostrarErro('aviso-erro', err.message);
    } finally {
      $('aviso-publicar').disabled = false;
    }
  });
})();
