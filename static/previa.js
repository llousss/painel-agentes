// Prévia de planilha anexada (.xlsx/.csv) numa janela, sem baixar: abas, letras das colunas e número das linhas,
// como no Excel. Usada no chat (anexos da "Resposta errada") e na tela Uso e custos.
// window.PreviaPlanilha.tem(nome) diz se o arquivo tem prévia; abrir({id, nome}) abre a janela.
(function () {
  'use strict';

  let dialogo = null;

  function el(tag, classe, texto) {
    const e = document.createElement(tag);
    if (classe) e.className = classe;
    if (texto !== undefined && texto !== null) e.textContent = texto;
    return e;
  }

  function letra(i) {
    let s = '';
    for (i += 1; i > 0; i = Math.floor((i - 1) / 26)) s = String.fromCharCode(65 + ((i - 1) % 26)) + s;
    return s;
  }

  function montar() {
    dialogo = el('dialog', 'dialogo previa-planilha');
    dialogo.setAttribute('aria-labelledby', 'previa-titulo');
    dialogo.innerHTML = '<div class="previa-caixa">'
      + '<header class="dialogo-topo"><div><h2 id="previa-titulo"></h2><p class="discreto previa-nota"></p></div>'
      + '<div class="previa-botoes"><a class="botao fantasma pequeno previa-baixar">Baixar</a>'
      + '<button type="button" class="botao fantasma pequeno previa-fechar" aria-label="Fechar (Esc)">✕</button></div></header>'
      + '<div class="previa-abas" role="tablist"></div>'
      + '<div class="previa-corpo"></div></div>';
    dialogo.querySelector('.previa-fechar').addEventListener('click', () => dialogo.close());
    dialogo.addEventListener('click', (ev) => { if (ev.target === dialogo) dialogo.close(); });  // clique fora fecha
    document.body.appendChild(dialogo);
  }

  function desenharAba(dados, i) {
    const aba = dados.abas[i];
    dialogo.querySelectorAll('.previa-abas button').forEach((b, j) => b.setAttribute('aria-selected', String(i === j)));
    const corpo = dialogo.querySelector('.previa-corpo');
    corpo.innerHTML = '';
    corpo.scrollTop = 0;
    corpo.scrollLeft = 0;
    const partes = [];
    if (aba.mais_linhas) partes.push(`mostrando as primeiras ${dados.max_linhas} linhas`);
    if (aba.mais_colunas) partes.push('algumas colunas do fim ficaram de fora');
    dialogo.querySelector('.previa-nota').textContent = partes.length
      ? `Prévia: ${partes.join('; ')}. Baixe para ver tudo.` : 'Prévia da planilha (só leitura).';
    if (!aba.linhas.length) {
      corpo.append(el('p', 'previa-vazia', 'Aba vazia.'));
      return;
    }
    const tabela = el('table');
    const cab = el('tr');
    cab.append(el('th', 'previa-canto'));
    aba.linhas[0].forEach((_, c) => cab.append(el('th', '', letra(c))));
    const thead = el('thead');
    thead.append(cab);
    const tbody = el('tbody');
    aba.linhas.forEach((linha, n) => {
      const tr = el('tr');
      tr.append(el('th', 'previa-num', String(n + 1)));
      linha.forEach((v) => {
        const td = el('td', /^-?(R\$ )?[\d.]*\d(,\d+)?%?$/.test(v) ? 'previa-numero' : '', v);
        if (v.length > 40) td.title = v;
        tr.append(td);
      });
      tbody.append(tr);
    });
    tabela.append(thead, tbody);
    corpo.append(tabela);
  }

  async function abrir(anexo) {
    if (!dialogo) montar();
    const url = `/api/anexos/${encodeURIComponent(anexo.id)}`;
    dialogo.querySelector('#previa-titulo').textContent = anexo.nome;
    dialogo.querySelector('.previa-nota').textContent = 'Carregando…';
    const baixar = dialogo.querySelector('.previa-baixar');
    baixar.href = url;
    baixar.setAttribute('download', anexo.nome);
    dialogo.querySelector('.previa-abas').innerHTML = '';
    dialogo.querySelector('.previa-corpo').innerHTML = '';
    if (!dialogo.open) dialogo.showModal();
    let dados;
    try {
      const resp = await fetch(`${url}/previa`, { credentials: 'same-origin' });
      if (resp.status === 401) { window.location.href = '/login'; return; }
      try { dados = await resp.json(); } catch (e) { dados = {}; }
      if (!resp.ok) throw new Error(dados.erro || `Erro ${resp.status}`);
    } catch (e) {
      dialogo.querySelector('.previa-nota').textContent = '';
      dialogo.querySelector('.previa-corpo').append(el('p', 'previa-vazia', e.message));
      return;
    }
    const abas = dialogo.querySelector('.previa-abas');
    abas.hidden = dados.abas.length < 2;
    dados.abas.forEach((aba, i) => {
      const b = el('button', 'previa-aba', aba.nome);
      b.type = 'button';
      b.setAttribute('role', 'tab');
      b.addEventListener('click', () => desenharAba(dados, i));
      abas.append(b);
    });
    desenharAba(dados, 0);
  }

  window.PreviaPlanilha = {
    tem: (nome) => /\.(xlsx|csv)$/i.test(nome || ''),
    abrir,
  };
})();
