// Markdown simples das respostas dos agentes: parágrafos, listas, tabelas, **negrito**, `código`, ### título.
// Sempre escapa o HTML antes. Usado no chat e na tela Uso e custos (conversa aberta pelo admin).
(() => {
  'use strict';
  const escapar = (t) => t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const inline = (t) => escapar(t)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  const celulas = (linha) => linha.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());

  function markdown(texto) {
    const linhas = (texto || '').replace(/\r/g, '').split('\n');
    const html = [];
    let i = 0;
    while (i < linhas.length) {
      const linha = linhas[i];
      if (!linha.trim()) { i += 1; continue; }
      if (/^\s*\|.*\|\s*$/.test(linha) && i + 1 < linhas.length && /^\s*\|?\s*:?-{2,}/.test(linhas[i + 1])) {
        const cab = celulas(linha);
        i += 2;
        const corpo = [];
        while (i < linhas.length && /^\s*\|.*\|\s*$/.test(linhas[i])) { corpo.push(celulas(linhas[i])); i += 1; }
        html.push('<div class="tabela-rolavel"><table><thead><tr>' + cab.map((c) => `<th>${inline(c)}</th>`).join('') +
          '</tr></thead><tbody>' + corpo.map((l) => '<tr>' + l.map((c) => `<td>${inline(c)}</td>`).join('') + '</tr>').join('') +
          '</tbody></table></div>');
        continue;
      }
      if (/^\s*[-*]\s+/.test(linha) || /^\s*\d+[.)]\s+/.test(linha)) {
        const ordenada = /^\s*\d+[.)]\s+/.test(linha);
        const itens = [];
        while (i < linhas.length && (ordenada ? /^\s*\d+[.)]\s+/ : /^\s*[-*]\s+/).test(linhas[i])) {
          itens.push(linhas[i].replace(ordenada ? /^\s*\d+[.)]\s+/ : /^\s*[-*]\s+/, ''));
          i += 1;
        }
        const tag = ordenada ? 'ol' : 'ul';
        html.push(`<${tag}>` + itens.map((t) => `<li>${inline(t)}</li>`).join('') + `</${tag}>`);
        continue;
      }
      if (/^#{1,4}\s+/.test(linha)) { html.push(`<h3>${inline(linha.replace(/^#{1,4}\s+/, ''))}</h3>`); i += 1; continue; }
      const paragrafo = [];
      while (i < linhas.length && linhas[i].trim() && !/^\s*([-*]\s+|\d+[.)]\s+|\||#{1,4}\s)/.test(linhas[i])) {
        paragrafo.push(inline(linhas[i])); i += 1;
      }
      if (paragrafo.length) html.push(`<p>${paragrafo.join('<br>')}</p>`);
      else { html.push(`<p>${inline(linha)}</p>`); i += 1; }
    }
    return html.join('');
  }

  window.Markdown = { html: markdown };
})();
