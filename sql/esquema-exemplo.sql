-- Esquema fictício do "ERP" desta versão pública: uma distribuidora inventada, criada só para o exemplo.
-- Não corresponde a nenhum ERP real. O script roda no SQLite (demonstração e testes); no SQL Server, use DATE e
-- DATETIME2 nas colunas de data, DECIMAL(12,2) nos valores e VARCHAR(n) nos textos.
--
-- Regras do exemplo:
--   cobrança ou despesa em aberto = paga_em vazio; vencida = em aberto e vence_em antes de hoje;
--   venda atrasada = prometido_para antes de hoje e situação que não é ENTREGUE nem CANCELADO.
CREATE TABLE clientes (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL,
    nome_busca TEXT NOT NULL,          -- minúsculas e sem acento
    documento TEXT NOT NULL,
    cidade TEXT NOT NULL,
    uf TEXT NOT NULL,
    ativo INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE produtos (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE,
    descricao TEXT NOT NULL,
    descricao_busca TEXT NOT NULL,     -- minúsculas e sem acento
    estoque_minimo INTEGER NOT NULL
);
CREATE TABLE estoque (
    produto_id INTEGER NOT NULL REFERENCES produtos (id),
    deposito TEXT NOT NULL,
    quantidade INTEGER NOT NULL,
    atualizado_em TEXT NOT NULL,
    PRIMARY KEY (produto_id, deposito)
);
CREATE TABLE vendas (
    id INTEGER PRIMARY KEY,
    numero INTEGER NOT NULL UNIQUE,
    cliente_id INTEGER NOT NULL REFERENCES clientes (id),
    criado_em TEXT NOT NULL,
    prometido_para TEXT NOT NULL,
    situacao TEXT NOT NULL CHECK (situacao IN ('ABERTO', 'SEPARACAO', 'DESPACHADO', 'ENTREGUE', 'CANCELADO'))
);
CREATE TABLE venda_itens (
    venda_id INTEGER NOT NULL REFERENCES vendas (id),
    produto_id INTEGER NOT NULL REFERENCES produtos (id),
    quantidade INTEGER NOT NULL,
    preco_unitario REAL NOT NULL,
    PRIMARY KEY (venda_id, produto_id)
);
CREATE TABLE cobrancas (
    id INTEGER PRIMARY KEY,
    numero TEXT NOT NULL UNIQUE,
    cliente_id INTEGER NOT NULL REFERENCES clientes (id),
    emitida_em TEXT NOT NULL,
    vence_em TEXT NOT NULL,
    valor REAL NOT NULL,
    paga_em TEXT
);
CREATE TABLE despesas (
    id INTEGER PRIMARY KEY,
    fornecedor TEXT NOT NULL,
    categoria TEXT NOT NULL,
    vence_em TEXT NOT NULL,
    valor REAL NOT NULL,
    paga_em TEXT
);
