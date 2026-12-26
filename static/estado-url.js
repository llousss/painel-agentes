// Estado da tela Uso e custos no endereço (#uso?mes=2026-11&pessoa=ana, #analise?mes=2026-11, #usuarios?q=ana&sem_uso=1): F5 e link
// mandado para outro admin abrem na mesma aba, mês e filtros. Cada aba guarda os seus filtros; o endereço mostra
// os da aba aberta. Usa replaceState: mudar filtro não enche o "Voltar" do navegador.
(() => {
  'use strict';
  const ABAS = ['uso', 'analise', 'usuarios', 'auditoria', 'configuracoes'];
  const filtros = Object.fromEntries(ABAS.map((a) => [a, new URLSearchParams()]));
  let aba = 'uso';

  const texto = location.hash.replace(/^#/, '');
  const [nome, consulta] = [texto.split('?')[0], texto.split('?').slice(1).join('?')];
  if (ABAS.includes(nome)) {
    aba = nome;
    filtros[nome] = new URLSearchParams(consulta);
  }

  function escrever() {
    const q = filtros[aba].toString();
    const hash = aba === 'uso' && !q ? '' : `#${aba}${q ? `?${q}` : ''}`;
    history.replaceState(null, '', location.pathname + hash);
  }

  window.EstadoUrl = {
    aba: () => aba,
    /** Os filtros guardados da aba (cópia). */
    ler: (qual) => new URLSearchParams(filtros[qual]),
    /** Troca os filtros da aba; valores vazios saem do endereço. */
    gravar(qual, valores) {
      const p = new URLSearchParams();
      Object.entries(valores).forEach(([k, v]) => { if (v !== '' && v !== null && v !== undefined && v !== false) p.set(k, v === true ? '1' : v); });
      filtros[qual] = p;
      if (qual === aba) escrever();
    },
    mostrar(qual) {
      aba = qual;
      escrever();
    },
  };
})();
