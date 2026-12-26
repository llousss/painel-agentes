# Painel de Agentes

[![testes](https://github.com/llousss/painel-agentes/actions/workflows/testes.yml/badge.svg)](https://github.com/llousss/painel-agentes/actions/workflows/testes.yml)

Painel web interno em que as pessoas perguntam em português e assistentes de IA respondem com dados do ERP. O modelo escolhe entre consultas prontas, só de leitura; ele nunca escreve SQL.

> **Cópia anonimizada.** O original é um sistema interno feito para uma transportadora. Aqui o esquema do banco, as consultas, as ferramentas, as instruções dos agentes, as regras de negócio, os limites e todos os dados foram **substituídos por um exemplo fictício**, uma distribuidora de papelaria inventada. Continuam com a lógica do original: o loop do agente, as proteções da consulta ao banco, o login, os limites de gasto, o registro de custos, a auditoria e as telas. Um terceiro agente, que dependia da estrutura real do ERP, ficou de fora.

![Resposta do agente Vendas e Estoque no modo demonstração](docs/telas/chat.png)

## O problema

Perguntas do dia a dia, como "o que está atrasado?" ou "quanto esse cliente deve?", têm resposta no ERP, mas exigem abrir a tela certa ou pedir um relatório ao TI. Colocar um modelo de linguagem na frente do banco resolve a parte da pergunta e cria outras:

- o modelo não pode alterar nada nem inventar consulta;
- cada pessoa só pode ver o que foi liberado para ela;
- cada pergunta custa dinheiro, e o gasto precisa ter teto;
- quando a resposta sai errada ou o dado não existe, alguém precisa ficar sabendo.

## Como funciona

```mermaid
flowchart LR
    P[Pessoa] -->|pergunta| W[Flask + Waitress]
    W --> L{Login, agente liberado,<br/>limite do mês}
    L -->|ok| A[Loop do agente]
    A <-->|ferramentas e resultados| C[API do Claude]
    A -->|nome da ferramenta + campos| F[Ferramentas<br/>validam a entrada]
    F -->|SQL fixo + parâmetros| B[(ERP<br/>só leitura)]
    A --> R[(Registro SQLite<br/>conversas, tokens, consultas)]
    R --> U[Uso e custos, análise,<br/>auditoria, fila de pedidos]
```

1. A pergunta entra com a data, a base padrão da pessoa e as bases liberadas.
2. O modelo pede uma ferramenta pelo nome. O código valida cada campo, confere a base e roda a consulta correspondente.
3. O resultado volta ao modelo, que responde ou pede outra ferramenta, até 8 passos por pergunta.
4. Tokens, custo, consultas e tempo ficam no registro. A tela mostra o que foi consultado e quanto custou.

| Agente | Quem usa | Responde sobre |
|---|---|---|
| Vendas e Estoque | todos | vendas por situação, atrasos, itens da venda, estoque por depósito, produtos abaixo do mínimo |
| Financeiro | só quem for liberado | cobranças em aberto e recebidas, despesas a pagar, vendas do período |

## Telas

Feitas no modo demonstração, com dados fictícios e modelo simulado.

| | |
|---|---|
| ![Agente Financeiro](docs/telas/financeiro.png) Duas consultas encadeadas: acha o cliente e filtra as cobranças | ![Uso e custos](docs/telas/uso.png) Gasto do mês, previsão e o que precisa de atenção |
| ![Análise](docs/telas/analise.png) Horários de uso e perguntas repetidas | ![Usuários](docs/telas/usuarios.png) Agentes, bases e gasto de cada pessoa |

## Decisões técnicas

**O modelo não escreve SQL.** Cada ferramenta aponta para uma consulta constante de `banco.py`, e os valores entram só como parâmetro (`?`). A conexão é curta e tem tempo limite; no SQL Server usa `READ UNCOMMITTED`, para não travar quem está trabalhando no ERP. Um teste confere que toda consulta é um único `SELECT`. O login do banco também deve ter permissão só de leitura: o código não substitui isso.

**Entrada do modelo é entrada não confiável.** Campo desconhecido, número fora da faixa, data inválida e curinga de `LIKE` são recusados com uma mensagem que o modelo consegue corrigir. Erro interno não vai para a tela nem para o modelo.

**Histórico só acrescentado, para o cache valer.** Instruções e ferramentas ficam fixas no começo da chamada; data e hora vão na mensagem da pessoa. Assim, as chamadas seguintes leem o prefixo do cache da API em vez de pagar por ele inteiro.

**Gasto com teto antes da pergunta.** Há um crédito mensal do painel e um limite por pessoa, conferidos antes de chamar a API. Cada pessoa roda uma pergunta por vez, porque perguntas em paralelo passariam pela conferência antes de o custo ser gravado.

**Falta de dado vira pedido.** Se nenhuma ferramenta responde, o agente registra o que faltou em vez de estimar. Perguntas iguais caem no mesmo pedido, o administrador tria a fila e quem perguntou é avisado quando a resposta passa a existir. Resposta marcada como errada segue o mesmo caminho, com comentário e anexos.

**Login sem atalho.** Senhas em scrypt, com o hash refeito no próximo acesso quando o custo aumenta; cookie assinado com HMAC-SHA512; token CSRF; Content Security Policy sem script embutido; bloqueio de 15 minutos após 5 erros. Trocar a senha ou encerrar sessões derruba os acessos abertos.

**Auditoria nos dois sentidos.** As ações dos administradores ficam registradas, sem senhas. A busca "Quem consultou" mostra quem pesquisou um cliente ou produto, e a própria busca também fica registrada.

**Planilha sem dependência.** O `.xlsx` do botão "Baixar Excel" e a prévia dos anexos usam só `zipfile` e XML da biblioteca padrão, com limite de tamanho e recusa de `DOCTYPE`.

## Stack

Python 3.13 · Flask 3.1 · Waitress · SDK `anthropic` · pyodbc (SQL Server) · SQLite · HTML, CSS e JavaScript sem framework · pytest · GitHub Actions

## Como rodar

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

### Modo demonstração

```powershell
.venv\Scripts\python demo.py
```

Abra http://127.0.0.1:8000 e entre com usuário `visitante` e senha `demonstracao`. `PORT` muda a porta e `DEMO_SENHA` muda a senha.

Roda sem SQL Server, sem chave da API, sem rede e sem custo. O `.env` não é lido, e os arquivos ficam numa pasta temporária, apagada ao encerrar.

- **Dados:** três bases SQLite com clientes, vendas e valores inventados.
- **Modelo:** simulado (`demo_modelo.py`). Não é IA: escolhe a ferramenta por palavras da pergunta e preenche um texto pronto. Ele reconhece os atalhos da tela e perguntas parecidas.
- **O que é de verdade:** o loop do agente, as ferramentas, o SQL, os limites, o registro e as telas.
- **O que é inventado:** o histórico de uso. Os tokens são estimados pelo tamanho do texto, então os custos da demonstração não medem nada.

### Com a API do Claude

Copie `.env.example` para `.env` e preencha a chave e a conexão. Depois crie o primeiro administrador e suba o painel:

```powershell
.venv\Scripts\python usuarios.py criar ana "Ana"
.venv\Scripts\python usuarios.py admin ana
.venv\Scripts\python app.py
```

O banco precisa ter as tabelas de `sql/esquema-exemplo.sql`. Nesta cópia, os testes e a demonstração usam SQLite; o caminho do SQL Server e as chamadas reais à API não foram executados aqui.

## Testes

```powershell
.venv\Scripts\python -m pip install pytest
.venv\Scripts\python -m pytest -q
```

Os testes não usam rede, chave nem SQL Server. Eles cobrem o loop do agente com um cliente falso, as consultas e ferramentas sobre as bases fictícias, login e permissões, limites, fila de pedidos, anexos, auditoria e planilhas. `tests/test_demo.py` sobe a demonstração com os sockets bloqueados.

## Estrutura

```
app.py                      rotas, login, limites e fila de perguntas
agente.py                   agentes, instruções e loop de ferramentas
banco.py · bases.py         consultas fixas e bases configuradas
ferramentas_*.py            o que cada agente pode consultar
registro.py · analise.py    conversas, custos, auditoria e análise de uso
pedidos.py · anexos.py      consultas que faltaram e respostas erradas
usuarios.py                 cadastro, senhas e permissões (também por linha de comando)
comparar_modelos.py         as mesmas perguntas em dois modelos, lado a lado (usa a API)
demo.py · demo_*.py         modo demonstração
sql/esquema-exemplo.sql     esquema fictício do ERP
static/ · templates/        telas
tests/                      testes
```

---

Código publicado para avaliação técnica. Sem licença de uso. Portfólio: https://matheusggl.pages.dev
