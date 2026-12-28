# 🗄️ Diagrama & Documentação do Banco de Dados — E-Commerce & ERP (Oracle 26ai)

Este documento mapeia toda a estrutura atual do schema **`ecommerce_owner`** (cofre de dados) e do usuário **`ecommerce_app`** (aplicação), incluindo tabelas, tipos de dados, chaves, cardinalidades, constraints, índices, seeds, package de contexto, 7 triggers, stored procedure, views e permissões de menor privilégio.

---

## 1. Diagrama Entidade-Relacionamento

```mermaid
%%{init: {
  'theme': 'base',
  'themeVariables': {
    'primaryColor': '#131722',
    'primaryTextColor': '#e2e8f0',
    'primaryBorderColor': '#7c3aed',
    'lineColor': '#a78bfa',
    'secondaryColor': '#0e1118',
    'tertiaryColor': '#1e2436',
    'fontFamily': 'JetBrains Mono, Consolas, monospace',
    'fontSize': '12px'
  }
}}%%
erDiagram
    %% ==========================================
    %% CATÁLOGO & VARIAÇÕES
    %% ==========================================
    PRODUTO ||--o{ ATRIBUTO_PRODUTO : "FK ON DELETE CASCADE"
    ATRIBUTO ||--o{ ATRIBUTO_PRODUTO : "FK"
    ATRIBUTO_PRODUTO ||--o{ INFORMACAO_ATRIBUTO : "FK (id_produto, id_atributo) ON DELETE CASCADE"
    PRODUTO ||--o{ VARIACAO : "FK ON DELETE CASCADE"
    VARIACAO ||--o{ VARIACAO_ATRIBUTO_INFORMACAO : "FK ON DELETE CASCADE"
    INFORMACAO_ATRIBUTO ||--o{ VARIACAO_ATRIBUTO_INFORMACAO : "FK ON DELETE CASCADE"

    %% ==========================================
    %% CLIENTES, PEDIDOS & HISTÓRICO
    %% ==========================================
    CLIENTE |o--o{ PEDIDO : "FK ON DELETE SET NULL (snapshot)"
    PEDIDO ||--o{ ITEM_PEDIDO : "FK"
    VARIACAO |o--o{ ITEM_PEDIDO : "FK ON DELETE SET NULL (snapshot)"
    PEDIDO ||--o{ HISTORICO : "FK"
    STATUS ||--o{ HISTORICO : "FK"

    %% ==========================================
    %% AUDITORIA DE ESTOQUE
    %% ==========================================
    VARIACAO |o--o{ MOVIMENTACAO_ESTOQUE : "FK ON DELETE SET NULL (snapshot)"

    %% ==========================================
    %% ENTIDADES & COLUNAS
    %% ==========================================
    PRODUTO {
        NUMBER_8 id_produto PK "IDENTITY"
        VARCHAR2_100 nome "NOT NULL"
        VARCHAR2_50 sku UK "NOT NULL · UPPER · sem /"
        NUMBER_10_2 preco "NOT NULL · CHECK >= 0"
    }

    ATRIBUTO {
        NUMBER_8 id_atributo PK "IDENTITY"
        VARCHAR2_30 codigo UK "NOT NULL"
        VARCHAR2_100 nome "NOT NULL"
    }

    STATUS {
        NUMBER_8 id_status PK "IDENTITY"
        VARCHAR2_30 codigo UK "NOT NULL"
        VARCHAR2_100 nome "NOT NULL"
    }

    CLIENTE {
        NUMBER_8 id_cliente PK "IDENTITY"
        VARCHAR2_150 nome "NOT NULL"
        VARCHAR2_150 email UK "NOT NULL · REGEX + LOWER"
        VARCHAR2_20 cpf_cnpj UK "NOT NULL · 11/14 DIG + MOD11"
        VARCHAR2_30 telefone UK "NOT NULL · ^55[1-9][0-9]{9,10}$"
    }

    PEDIDO {
        NUMBER_8 id_pedido PK "IDENTITY"
        NUMBER_8 id_cliente FK "NULL · ON DELETE SET NULL"
        VARCHAR2_150 cliente_nome "NOT NULL · snapshot"
        VARCHAR2_150 cliente_email "NOT NULL · snapshot"
        VARCHAR2_20 cliente_cpf_cnpj "NOT NULL · snapshot"
        VARCHAR2_30 cliente_telefone "NOT NULL · snapshot"
        TIMESTAMP dt_pedido "DEFAULT CURRENT_TIMESTAMP"
    }

    ATRIBUTO_PRODUTO {
        NUMBER_8 id_produto PK,FK "ON DELETE CASCADE"
        NUMBER_8 id_atributo PK,FK
    }

    INFORMACAO_ATRIBUTO {
        NUMBER_8 id_informacao PK "IDENTITY"
        VARCHAR2_100 descricao "NOT NULL"
        NUMBER_8 id_produto FK "NOT NULL · ON DELETE CASCADE"
        NUMBER_8 id_atributo FK "NOT NULL · ON DELETE CASCADE"
    }

    VARIACAO {
        NUMBER_8 id_variacao PK "IDENTITY"
        NUMBER_8 id_produto FK "NOT NULL · ON DELETE CASCADE"
        VARCHAR2_60 sku_variacao UK "NOT NULL · UPPER · sem /"
        NUMBER_8 estoque "DEFAULT 0 · CHECK >= 0"
    }

    VARIACAO_ATRIBUTO_INFORMACAO {
        NUMBER_8 id_variacao PK,FK "ON DELETE CASCADE"
        NUMBER_8 id_informacao PK,FK "ON DELETE CASCADE"
    }

    ITEM_PEDIDO {
        NUMBER_8 id_item_pedido PK "IDENTITY"
        NUMBER_8 id_variacao FK "NULL · ON DELETE SET NULL"
        NUMBER_8 id_pedido FK "NOT NULL"
        VARCHAR2_60 sku_variacao "NOT NULL · snapshot"
        VARCHAR2_100 nome_produto "NOT NULL · snapshot"
        NUMBER_8 quantidade "NOT NULL · CHECK > 0"
        NUMBER_10_2 preco_unitario "NOT NULL · CHECK >= 0 · snapshot"
    }

    HISTORICO {
        NUMBER_8 id_status_historico PK "IDENTITY"
        NUMBER_8 id_status FK "NOT NULL"
        NUMBER_8 id_pedido FK "NOT NULL"
        TIMESTAMP dt_atualizacao "DEFAULT CURRENT_TIMESTAMP"
        VARCHAR2_255 comentario "NULL"
    }

    MOVIMENTACAO_ESTOQUE {
        NUMBER_8 id_movimentacao PK "IDENTITY"
        NUMBER_8 id_variacao FK "NULL · ON DELETE SET NULL"
        VARCHAR2_60 sku_variacao "NOT NULL · snapshot"
        NUMBER_8 estoque_anterior "NOT NULL"
        NUMBER_8 estoque_novo "NOT NULL"
        NUMBER_9 diferenca "NOT NULL · folga defensiva"
        VARCHAR2_30 tipo "AJUSTE_MANUAL | VENDA_PEDIDO | AJUSTE_BANCO"
        VARCHAR2_100 usuario "NOT NULL · JWT ou BANCO:USER"
        VARCHAR2_45 ip_origem "NOT NULL · HTTP ou SYS_CONTEXT"
        VARCHAR2_255 motivo "NULL"
        TIMESTAMP dt_movimentacao "DEFAULT CURRENT_TIMESTAMP"
    }
```

---

## 2. Schemas & Usuários

| Usuário / Schema | Tipo | Função |
| :--- | :--- | :--- |
| **`ecommerce_owner`** | `NO AUTHENTICATION` | Schema cofre (dono de todas as tabelas, views, triggers, procedure, índices e package). |
| **`ecommerce_app`** | `IDENTIFIED BY "..."` | Usuário usado pela API Flask (`CREATE SESSION`). Acessa os objetos via `SYNONYM` com privilégios mínimos. |

---

## 3. Regras de Integridade & Índices

### Constraints `CHECK` e `UNIQUE`
- **`PRODUTO`**:
  - `sku`: `UNIQUE`, `chk_produto_sku_upper` (`sku = UPPER(sku)`) e `chk_produto_sku_sem_barra` (`INSTR(sku, '/') = 0`).
  - `preco`: `chk_produto_preco` (`preco >= 0`).
- **`VARIACAO`**:
  - `sku_variacao`: `UNIQUE`, `chk_variacao_sku_upper` (`sku_variacao = UPPER(sku_variacao)`) e `chk_variacao_sku_sem_barra` (`INSTR(sku_variacao, '/') = 0`).
  - `estoque`: `chk_variacao_estoque` (`estoque >= 0`).
- **`CLIENTE`**:
  - `email`: `UNIQUE`, regex de e-mail (`chk_cliente_email`) e `email = LOWER(email)` (`chk_cliente_email_lower`).
  - `telefone`: `UNIQUE`, formato brasileiro com DDI `55` (`^55[1-9][0-9]{9,10}$`).
  - `cpf_cnpj`: `UNIQUE`, apenas 11 ou 14 dígitos numéricos (`^([0-9]{11}|[0-9]{14})$`).
- **`ITEM_PEDIDO`**:
  - `quantidade > 0`.
  - `preco_unitario`: `chk_ip_preco` (`preco_unitario >= 0`).

### Comportamento de Exclusão (`ON DELETE`)
- **`ON DELETE CASCADE`** (árvore de produto): apagar um `PRODUTO` remove automaticamente `VARIACAO`, `ATRIBUTO_PRODUTO`, `INFORMACAO_ATRIBUTO` e `VARIACAO_ATRIBUTO_INFORMACAO`.
- **`ON DELETE SET NULL`** (preservação de histórico / snapshot):
  - Apagar um `CLIENTE` mantém `PEDIDO` intacto (`id_cliente` vira `NULL`, mas `cliente_nome`, `cliente_email`, `cliente_cpf_cnpj` e `cliente_telefone` continuam gravados).
  - Apagar uma `VARIACAO` (ou `PRODUTO`) mantém `ITEM_PEDIDO` e `MOVIMENTACAO_ESTOQUE` intactos (`id_variacao` vira `NULL`, mas `sku_variacao`, `nome_produto` e `preco_unitario` permanecem congelados).

### Índices
| Índice | Tabela | Coluna(s) | Finalidade |
| :--- | :--- | :--- | :--- |
| `idx_mov_est_sku` | `MOVIMENTACAO_ESTOQUE` | `UPPER(sku_variacao)` | Acelerar o filtro `WHERE UPPER(sku_variacao) = :sku` na API sem precisar alterar a query. |
| `idx_mov_est_dt` | `MOVIMENTACAO_ESTOQUE` | `dt_movimentacao DESC` | Acelerar ordenação das movimentações mais recentes. |

---

## 4. Seed Inicial (Dados Base)

| Tabela | Registros Inseridos |
| :--- | :--- |
| **`ATRIBUTO`** | `('tam', 'Tamanho')`, `('cor', 'Cor')` |
| **`STATUS`** | `('pendente', 'Pendente')`, `('pago', 'Pago')`, `('faturado', 'Faturado')`, `('enviado', 'Enviado')`, `('entregue', 'Entregue')`, `('cancelado', 'Cancelado')` |

---

## 5. Package de Contexto, Triggers & Stored Procedure (PL/SQL)

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'lineColor': '#a78bfa', 'fontFamily': 'JetBrains Mono, Consolas, monospace'}}}%%
flowchart TD
    classDef pkg fill:#312e81,stroke:#818cf8,stroke-width:2px,color:#e0e7ff;
    classDef trg fill:#131722,stroke:#7c3aed,stroke-width:1.5px,color:#e2e8f0;
    classDef prc fill:#1e3a5f,stroke:#38bdf8,stroke-width:2px,color:#e0f2fe;
    classDef val fill:#064e3b,stroke:#10b981,stroke-width:1.5px,color:#d1fae5;

    PKG["<b>pkg_sku_ctx</b><br/>• g_ignorar_check_variacao (BOOLEAN)<br/>• g_excluindo_produto (BOOLEAN)<br/>• g_ajustando_via_prc (BOOLEAN)"]:::pkg

    subgraph SKU["Controle de SKU & Variação Padrão (SKU-U)"]
        T1["<b>trg_produto_variacao_unica</b><br/>AFTER INSERT ON PRODUTO"]:::trg
        T2["<b>trg_produto_sku_unico_global</b><br/>BEFORE INSERT/UPDATE sku ON PRODUTO"]:::trg
        T3["<b>trg_variacao_sku_unico_global</b><br/>BEFORE INSERT/UPDATE sku_variacao ON VARIACAO"]:::trg
        T5["<b>trg_produto_delete_ctx</b><br/>COMPOUND DELETE ON PRODUTO"]:::trg
        T6["<b>trg_variacao_garante_unica</b><br/>COMPOUND DELETE ON VARIACAO"]:::trg
    end

    subgraph EST["Auditoria de Estoque"]
        PRC["<b>prc_ajustar_estoque</b><br/>Stored Procedure (API + SQL)"]:::prc
        T7["<b>trg_variacao_audit_estoque</b><br/>AFTER UPDATE estoque ON VARIACAO"]:::trg
    end

    subgraph CLI["Validação de Documento"]
        T4["<b>trg_cliente_valida_cpf_cnpj</b><br/>BEFORE INSERT/UPDATE cpf_cnpj ON CLIENTE"]:::val
    end

    T1 -->|liga/desliga g_ignorar_check_variacao| PKG
    T3 -->|consulta g_ignorar_check_variacao| PKG
    T5 -->|liga/desliga g_excluindo_produto| PKG
    T6 -->|consulta g_excluindo_produto| PKG
    PRC -->|liga/desliga g_ajustando_via_prc| PKG
    T7 -->|consulta g_ajustando_via_prc| PKG
```

### Package & Triggers

| Objeto | Tabela / Evento | O que faz |
| :--- | :--- | :--- |
| **`pkg_sku_ctx`** | Package global de sessão | Evita erro de *mutating table* (`ORA-04091`), coordena exclusão de produto pai vs. recriação de `SKU-U` e impede log duplicado de estoque. |
| **`trg_produto_variacao_unica`** | `AFTER INSERT` em `PRODUTO` | Cria automaticamente a variação padrão `SKU-U` (`estoque = 0`), vincula o atributo `tam` (`Único`) caso alguém insira direto no SQL. |
| **`trg_produto_sku_unico_global`** | `BEFORE INSERT OR UPDATE OF sku` em `PRODUTO` | Impede que o SKU de um produto pai seja igual ao SKU de qualquer variação (`-20001`). |
| **`trg_variacao_sku_unico_global`** | `BEFORE INSERT OR UPDATE OF sku_variacao` em `VARIACAO` | Impede que o SKU de uma variação seja igual ao SKU de qualquer produto pai (`-20002`), ignorando quando `g_ignorar_check_variacao = TRUE`. |
| **`trg_cliente_valida_cpf_cnpj`** | `BEFORE INSERT OR UPDATE OF cpf_cnpj` em `CLIENTE` | Valida formato (`11` ou `14` dígitos numéricos antes do `TO_NUMBER`), rejeita dígitos repetidos e valida os dígitos verificadores pelo **Módulo 11** (`-20010` a `-20013`). |
| **`trg_produto_delete_ctx`** | `COMPOUND DELETE` em `PRODUTO` | Ativa `g_excluindo_produto = TRUE` antes do `DELETE` e volta para `FALSE` depois, evitando que `trg_variacao_garante_unica` recrie `SKU-U` durante o cascade. |
| **`trg_variacao_garante_unica`** | `COMPOUND DELETE` em `VARIACAO` | Se um produto ficar com 0 variações (fora de exclusão do pai), limpa atributos/valores órfãos e recria automaticamente `SKU-U` (`Tamanho: Único`, `estoque = 0`). |
| **`trg_variacao_audit_estoque`** | `AFTER UPDATE OF estoque` em `VARIACAO` | Atua quando `OLD.estoque != NEW.estoque` e `g_ajustando_via_prc = FALSE` (ou seja, alterações diretas via SQL), gravando em `MOVIMENTACAO_ESTOQUE` como `AJUSTE_BANCO` com `SESSION_USER` e `IP_ADDRESS` (`NVL(..., 'BANCO_LOCAL')`). |

### Stored Procedure `prc_ajustar_estoque`

Centraliza todo ajuste de estoque feito pela API (`POST /api/estoque` e `POST /api/pedidos`) e também pode ser chamada diretamente no SQL:

- Valida `p_estoque_novo` (não pode ser `NULL`, negativo nem decimal) e `p_tipo` (obrigatório, normalizado em maiúsculas).
- Usa `SUBSTR` defensivo nos campos de texto (`tipo`, `usuario`, `ip_origem`, `motivo`).
- Bloqueia a linha com `SELECT ... FOR UPDATE`.
- Liga `pkg_sku_ctx.g_ajustando_via_prc := TRUE` durante o `UPDATE VARIACAO` (e reseta em `EXCEPTION`) para evitar que a Trigger 7 grave log duplicado.
- Se `p_usuario` ou `p_ip_origem` não forem enviados (chamada direta via SQL), preenche automaticamente com `'BANCO:' || SYS_CONTEXT('USERENV', 'SESSION_USER')` e `SYS_CONTEXT('USERENV', 'IP_ADDRESS')`.
- Retorna `p_est_anterior` via parâmetro `OUT`.

| Código de Erro | Motivo |
| :--- | :--- |
| `ORA-20020` | Estoque `NULL`, negativo ou decimal. |
| `ORA-20021` | Variação (`p_sku_variacao`) não encontrada. |
| `ORA-20022` | `p_tipo` vazio ou nulo. |

---

## 6. Views

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'lineColor': '#38bdf8', 'fontFamily': 'JetBrains Mono, Consolas, monospace'}}}%%
flowchart LR
    classDef tbl fill:#0e1118,stroke:#475569,stroke-width:1.5px,color:#cbd5e1;
    classDef vw fill:#1e1b4b,stroke:#7c3aed,stroke-width:2px,color:#f5f3ff;

    P[PRODUTO]:::tbl --> V1[["VW_CATALOGO_VARIACOES"]]:::vw
    V[VARIACAO]:::tbl --> V1
    VAI[VARIACAO_ATRIBUTO_INFORMACAO]:::tbl --> V1
    IA[INFORMACAO_ATRIBUTO]:::tbl --> V1
    A[ATRIBUTO]:::tbl --> V1

    PED[PEDIDO]:::tbl --> V2[["VW_PEDIDO_ITENS"]]:::vw
    IP[ITEM_PEDIDO]:::tbl --> V2

    PED --> V3[["VW_PEDIDOS_RESUMO"]]:::vw
    IP --> V3
    H[HISTORICO]:::tbl --> V3
    S[STATUS]:::tbl --> V3
```

| View | Tabelas Origem | Colunas / Resumo |
| :--- | :--- | :--- |
| **`VW_CATALOGO_VARIACOES`** | `PRODUTO`, `VARIACAO`, `VARIACAO_ATRIBUTO_INFORMACAO`, `INFORMACAO_ATRIBUTO`, `ATRIBUTO` | Lista cada variação com `sku_pai`, `nome_produto`, `preco`, `estoque` e `atributos` concatenados via `LISTAGG` (ou `'Sem atributo'`). |
| **`VW_PEDIDO_ITENS`** | `PEDIDO`, `ITEM_PEDIDO` | Une o snapshot do cliente com cada item do pedido e calcula `subtotal` (`quantidade * preco_unitario`). |
| **`VW_PEDIDOS_RESUMO`** | `PEDIDO`, `ITEM_PEDIDO`, `HISTORICO`, `STATUS` | Agrupa por pedido trazendo `qtd_total_itens`, `valor_total` e o último status registrado (`status_atual`). |

---

## 7. Permissões (Menor Privilégio) & Sinônimos (`ecommerce_app`)

| Categoria | Objetos | Privilégios |
| :--- | :--- | :--- |
| **Catálogo & Clientes (CRUD)** | `PRODUTO`, `CLIENTE`, `ATRIBUTO_PRODUTO`, `INFORMACAO_ATRIBUTO`, `VARIACAO`, `VARIACAO_ATRIBUTO_INFORMACAO` | `SELECT, INSERT, UPDATE, DELETE` |
| **Pedidos & Histórico (Append-only)** | `PEDIDO`, `ITEM_PEDIDO`, `HISTORICO` | `SELECT, INSERT` *(sem UPDATE/DELETE)* |
| **Domínio & Auditoria (Somente leitura)** | `ATRIBUTO`, `STATUS`, `MOVIMENTACAO_ESTOQUE` | `SELECT` *(sem escrita direta)* |
| **Views** | `VW_CATALOGO_VARIACOES`, `VW_PEDIDO_ITENS`, `VW_PEDIDOS_RESUMO` | `SELECT` |
| **Package & Procedure** | `pkg_sku_ctx`, `prc_ajustar_estoque` | `EXECUTE` |

Todos os objetos acima possuem `SYNONYM` correspondente criado dentro de `ecommerce_app` apontando para `ecommerce_owner`.