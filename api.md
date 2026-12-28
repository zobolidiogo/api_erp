# Documentação Técnica da API — E-Commerce & ERP Integrator (`api_erp`)

Referência técnica completa de arquitetura, segurança, regras de negócio e endpoints da API RESTful construída em **Python/Flask** sobre **Oracle Autonomous Database 26ai**.

---

## 1. Arquitetura & Organização do Projeto

A aplicação foi estruturada de forma modular utilizando **Application Factory** (`create_app()`) e **Flask Blueprints**, separando claramente as responsabilidades de inicialização, banco de dados, utilitários e rotas.

```txt
api_erp/
├── main.py                      # Entry point Flask (load_dotenv, create_app, error handlers)
├── schema.sql                   # Script DDL/PLSQL master (Oracle 26ai)
├── requirements.txt             # Dependências Python
├── diagrama.md                  # Documentação completa do banco de dados
├── diagrama.pdf                 # Diagrama ER visual base
├── api.md                       # Documentação técnica detalhada da API
├── README.md                    # Visão geral do projeto
├── backend/
│   ├── __init__.py              # Pacote vazio (criação do app centralizada em main.py)
│   ├── db.py                    # Pool de conexões Oracle e helpers de query/execute
│   ├── helpers.py               # JWT, rate limit, validações e utilitários
│   └── routes/
│       ├── __init__.py
│       ├── api_routes.py        # Blueprint com todas as rotas /api/*
│       └── frontend_routes.py   # Blueprint das telas HTML (/ e /dashboard/*)
├── static/
│   └── favicon.ico
└── templates/
    ├── index.html               # Documentação interativa da API
    ├── dashboard.html
    ├── pedidos.html
    ├── pedido_detalhe.html
    ├── produtos.html
    ├── produto_detalhe.html
    ├── clientes.html
    ├── cliente_detalhe.html
    ├── movimentacoes.html
    └── erro.html                # Página customizada para erros 404/405/500
```

### Ordem de Inicialização (`main.py`)
1. `load_dotenv(...)` carrega as variáveis de ambiente do `.env` **antes** de importar `backend.helpers` (evitando `KeyError` ao ler `JWT_SECRET`, `API_USER` e `API_PASS`).
2. `create_app()` instancia o `Flask`, define `template_folder` e `static_folder` apontando para a raiz, desativa `ensure_ascii` (mantendo acentuação UTF-8 limpa no JSON), registra o hook global `before_request(aplicar_rate_limit)` e acopla os blueprints `frontend_bp` e `api_bp`.
3. Os handlers globais `@app.errorhandler` interceptam `404`, `405` e `500`, devolvendo JSON padronizado nas rotas `/api/*` e renderizando `templates/erro.html` nas rotas de navegador.

---

## 2. Segurança, Autenticação & Rate Limit

### 2.1 Autenticação JWT (`Bearer Token`)
- Todas as rotas `/api/*` (exceto `/api/health` e `/api/login`) são protegidas pelo decorator `@require_token`.
- O token é assinado com **HS256** (`JWT_SECRET`), expira em **2 horas** e carrega as claims:
  - `sub`: identificador do usuário logado (`admin` ou `user`).
  - `role`: perfil de acesso (`"admin"` ou `"demo"`).
  - `exp`: timestamp UTC de expiração.
- Cabeçalho obrigatório nas requisições protegidas:
  ```http
  Authorization: Bearer <seu_token_jwt>
  ```

### 2.2 Conta de Demonstração (`demo`) & Conformidade LGPD
Criada para permitir testes públicos no portfólio sem comprometer a integridade ou a privacidade dos dados:
- **Credenciais:** usuário `user` / senha `user`.
- **Métodos permitidos:**
  - `GET`: liberado (com mascaramento de dados sensíveis).
  - `POST`: limitado a **10 requisições por hora por IP** (`DEMO_POST_LIMIT_MAX = 10`, janela de `3600s`). Login não consome essa cota.
  - `PUT` e `DELETE`: **bloqueados** (`403 Forbidden`).
- **Omissão de dados sensíveis (LGPD):**
  - `GET /api/clientes` e `GET /api/clientes/{id}`: omitem `email`, `cpf_cnpj` e `telefone`.
  - `GET /api/pedidos` e `GET /api/pedidos/{id}`: omitem `email_cliente`, `cpf_cnpj` e `telefone`.
  - `GET /api/pedidos/{id}/itens`: omite `email_cliente`, `cpf_cnpj` e `telefone`.
  - `POST /api/pedidos`: omite `email_cliente` na resposta de criação.
  - `GET /api/estoque/historico`: omite `usuario` e `ip_origem`.

### 2.3 Rate Limit & Proteção contra Força Bruta
Implementados em memória com `collections.deque` e `threading.Lock` (seguro para múltiplas threads):

| Escopo | Limite | Janela | Header `X-RateLimit-Scope` |
| :--- | :--- | :--- | :--- |
| **Por IP** | `60 req/min` | `60s` | `ip` |
| **Global (API inteira)** | `300 req/min` | `60s` | `global` |
| **Login (falhas por IP)** | `5 tentativas` | `900s` (15 min) | `login-bruteforce` |
| **POST do usuário `demo`** | `10 req/hora` por IP | `3600s` (1h) | `demo-post-hourly` |

- Ao exceder qualquer limite, a API responde **`429 Too Many Requests`** com o header `Retry-After` indicando os segundos restantes.
- Ao acertar o login, o histórico de falhas daquele IP é limpo imediatamente.
- O IP real do cliente é obtido via `X-Forwarded-For` (primeiro IP da lista, com fallback para `request.remote_addr`) e **truncado em 45 caracteres** para nunca estourar a coluna `ip_origem VARCHAR2(45)` do Oracle.
- **`GET /api/health`** não passa pelo rate limit para não atrapalhar rotinas de monitoramento.

### 2.4 Tratamento Global de Erros (`404`, `405`, `500`)
- Nas rotas que começam com `/api/`, retorna JSON padronizado:
  ```json
  {
    "erro": "A rota '/api/nao-existe' não existe. Confira os endpoints disponíveis na documentação.",
    "status": 404,
    "rota": "/api/nao-existe"
  }
  ```
- Nas rotas de navegador (`/` e `/dashboard/*`), renderiza `templates/erro.html` com atalhos para voltar à documentação ou ao dashboard.

---

## 3. Regras de Negócio Globais (Dupla Validação: Backend + Oracle)

### 3.1 Regras de SKU (`PRODUTO` e `VARIACAO`)
- **Case-insensitive:** todos os SKUs recebidos na API são normalizados com `.strip().upper()` e protegidos no banco pelas constraints `CHECK (sku = UPPER(sku))` e `CHECK (sku_variacao = UPPER(sku_variacao))`.
- **Unicidade global (pai ↔ variação):** não podem existir:
  - Dois produtos pais com o mesmo SKU.
  - Duas variações com o mesmo SKU.
  - Uma variação com o SKU de qualquer produto pai (nem o inverso).
  - SKUs duplicados dentro do mesmo payload.
  - *No backend:* validado por `_verificar_sku_global_livre` (retorna `409 Conflict`).
  - *No banco:* garantido pelas triggers `trg_produto_sku_unico_global` (`-20001`) e `trg_variacao_sku_unico_global` (`-20002`).
- **Proibido usar barra (`/`):**
  - No Flask, o conversor `<string:sku>` não aceita `/` na URL (mesmo com `%2F`, o padrão WSGI decodifica o caminho antes do roteamento e gera `404`).
  - Por isso, a barra `/` é proibida tanto no backend (`_validar_payload_produto`) quanto no Oracle via `CHECK (INSTR(sku, '/') = 0)` e `CHECK (INSTR(sku_variacao, '/') = 0)`.
- **Espaços na URL:** SKUs aceitam espaços normalmente. Fora do navegador (cURL, Postman, integrações), use **Percent-encoding** (`%20`), ex.: `CAMISA%20MARROM`.

### 3.2 Variação Padrão (`SKU-U`)
- Todo produto precisa ter ao menos uma variação (o estoque e os pedidos sempre apontam para `VARIACAO`).
- Se um produto for criado **sem** `variacoes`, o backend cria automaticamente a variação `SKU-U` (`Tamanho: Único`, `estoque = 0`). Caso alguém insira direto via SQL, a trigger `trg_produto_variacao_unica` faz o mesmo.
- Se a **última variação** de um produto for excluída, tanto o backend (`DELETE /api/variacoes/{sku}`) quanto o banco (`trg_variacao_garante_unica`) recriam `SKU-U` automaticamente e limpam atributos/valores órfãos.
- Ao excluir o **produto pai**, a flag `pkg_sku_ctx.g_excluindo_produto := TRUE` (e a trigger `trg_produto_delete_ctx` no SQL direto) impede a recriação fantasma de `SKU-U` durante o cascade.

### 3.3 Snapshots & Imutabilidade de Histórico
- **`PEDIDO`**: grava `id_cliente` com `ON DELETE SET NULL`, mas congela `cliente_nome`, `cliente_email`, `cliente_cpf_cnpj` e `cliente_telefone`. Excluir ou editar um cliente **não** altera nem apaga pedidos antigos.
- **`ITEM_PEDIDO`**: grava `id_variacao` com `ON DELETE SET NULL`, mas congela `sku_variacao`, `nome_produto` e `preco_unitario`.
- **`MOVIMENTACAO_ESTOQUE`**: grava `id_variacao` com `ON DELETE SET NULL`, mas congela `sku_variacao`, saldos, `diferenca`, `tipo`, `usuario`, `ip_origem` e `motivo`.

### 3.4 Auditoria de Estoque (Stored Procedure + Trigger de Fallback)
- **`POST /api/estoque`** (`AJUSTE_MANUAL`) e **`POST /api/pedidos`** (`VENDA_PEDIDO`) chamam exclusivamente a Stored Procedure **`prc_ajustar_estoque`**.
- A procedure trava a linha (`SELECT ... FOR UPDATE`), valida estoque inteiro `>= 0` (`ORA-20020`) e tipo obrigatório (`ORA-20022`), ativa `pkg_sku_ctx.g_ajustando_via_prc := TRUE`, atualiza `VARIACAO`, desativa a flag e grava o log em `MOVIMENTACAO_ESTOQUE`.
- Se alguém rodar um **`UPDATE VARIACAO SET estoque = ...`** direto no SQL (fora da API), a trigger **`trg_variacao_audit_estoque`** percebe que a flag está `FALSE` e registra automaticamente como **`AJUSTE_BANCO`** usando `SYS_CONTEXT('USERENV', 'SESSION_USER')` e `SYS_CONTEXT('USERENV', 'IP_ADDRESS')` (fallback `'BANCO_LOCAL'`).
- Como a procedure executa com privilégios do dono (`ecommerce_owner`), o usuário da API (`ecommerce_app`) possui **apenas `SELECT`** em `MOVIMENTACAO_ESTOQUE`, tornando o log imutável para a aplicação.

---

## 4. Referência de Endpoints

### 4.1 API Gateway

#### `GET /api/health`
Público (sem token e sem rate limit). Executa `SELECT 1 AS ok FROM DUAL` para validar se a API e o Oracle estão saudáveis.
- **`200 OK`:** `{"status": "online", "db": 1}`
- **`500 Internal Server Error`:** `{"status": "erro", "detalhe": "..."}`

#### `POST /api/login`
Público (com proteção contra força bruta). Gera token JWT Bearer válido por 2 horas.
- **Body:**
  ```json
  {
    "usuario": "user",
    "senha": "user"
  }
  ```
- **`200 OK`:**
  ```json
  {
    "token": "eyJhbGciOiJIUzI1NiIs...",
    "tipo": "Bearer",
    "role": "demo",
    "expira_em": "2h"
  }
  ```
- **`401 Unauthorized`:** credenciais inválidas (informa quantas tentativas restam antes do bloqueio).
- **`429 Too Many Requests`:** IP bloqueado por 15 minutos após 5 falhas.

---

### 4.2 Catalog Service

#### `GET /api/catalogo` *(Token)*
Retorna todos os produtos agrupados com suas variações, atributos (`cor`, `tamanho`) e saldo de estoque atual. Ordenado por `id_produto`, `id_variacao` e código do atributo.

#### `GET /api/catalogo/{sku}` *(Token)*
Retorna um produto específico pelo SKU pai (*case-insensitive*; use `%20` para espaços fora do navegador).
- **`200 OK`:** objeto do produto com `variacoes`.
- **`404 Not Found`:** produto não encontrado.

#### `POST /api/produtos` *(Token)*
Cadastra um produto simples ou com variações.
- **Regras:**
  - Campos obrigatórios: `nome_produto`, `sku` (sem `/`), `preco` (número finito `>= 0`).
  - Se `tem_variacoes` e `variacoes` forem omitidos → cria produto simples com `SKU-U` (`Tamanho: Único`).
  - Se enviar `variacoes`, informe também `tem_variacoes` (ex.: `["cor", "tamanho"]`). Cada variação deve informar exatamente todos os atributos declarados, sem valores vazios e com `sku_variacao` único global (sem `/`).
- **Exemplo (com variações):**
  ```json
  {
    "nome_produto": "Camiseta Preta",
    "sku": "CAM-002",
    "preco": 89.9,
    "tem_variacoes": ["cor", "tamanho"],
    "variacoes": [
      {
        "sku_variacao": "CAM-002-PM",
        "atributos": { "cor": "Preto", "tamanho": "M" }
      }
    ]
  }
  ```
- **`201 Created`** · **`400 Bad Request`** · **`409 Conflict`** (SKU já existe)

#### `PUT /api/produtos/{sku_atual}` *(Token · bloqueado para `demo`)*
Atualiza os dados base do produto e, opcionalmente, sincroniza suas variações. **Não altera estoque.**
- **Sem `variacoes` no payload:** atualiza apenas `nome_produto`, `sku` e `preco`, mantendo todas as variações intactas.
- **Com `tem_variacoes` + `variacoes`:**
  - **Reenvie todas as variações que deseja manter + as novas.**
  - Variações que já existiam preservam seu `id_variacao` e o saldo de estoque (permitindo corrigir atributos, como trocar tamanho `M` → `P` no mesmo SKU, ou capitalização `p` → `P`).
  - Variações omitidas são removidas (com a flag `g_excluindo_produto` ligada durante o loop para evitar que a Trigger 6 recrie `SKU-U` no meio do `PUT`), preservando pedidos e logs via snapshot.
  - Ao final, valores e atributos órfãos são removidos automaticamente de `INFORMACAO_ATRIBUTO` e `ATRIBUTO_PRODUTO`.
- **`200 OK`** · **`400 Bad Request`** · **`404 Not Found`** · **`409 Conflict`**

#### `DELETE /api/produtos/{sku}` *(Token · bloqueado para `demo`)*
Exclui o produto pai e toda a sua árvore de variações e atributos (`ON DELETE CASCADE`). Pedidos e movimentações de estoque permanecem preservados via snapshot (`ON DELETE SET NULL`).
- **`200 OK`** · **`404 Not Found`**

#### `DELETE /api/variacoes/{sku_variacao}` *(Token · bloqueado para `demo`)*
Exclui uma variação específica e limpa atributos órfãos. Caso seja a última variação do produto, recria automaticamente `SKU-U` (`Tamanho: Único`, `estoque = 0`).
- **`200 OK`** (inclui o campo booleano `variacao_padrao_criada`) · **`404 Not Found`**

---

### 4.3 Stock Service

#### `GET /api/estoque` *(Token)*
Lista o saldo de estoque de todas as variações, ordenado por `id_produto` e `id_variacao`.

#### `GET /api/estoque/produto/{sku_pai}` *(Token)*
Lista o saldo de estoque de todas as variações vinculadas a um SKU pai (`404` se não houver nenhuma).

#### `GET /api/estoque/variacao/{sku_variacao}` *(Token)*
Consulta pontual do saldo de uma variação específica (`404` se não existir).

#### `GET /api/estoque/historico` *(Token)*
Retorna até as **200 movimentações mais recentes** da tabela imutável `MOVIMENTACAO_ESTOQUE`.
- **Query Params opcionais:**
  - `sku_variacao`: filtra pelo SKU da variação (*case-insensitive*).
  - `tipo`: `AJUSTE_MANUAL`, `VENDA_PEDIDO` ou `AJUSTE_BANCO`.
- **LGPD (`demo`):** omite `usuario` e `ip_origem`.

#### `POST /api/estoque` *(Token)*
Atualiza o estoque de uma ou mais variações em lote atômico através da procedure `prc_ajustar_estoque`.
- **Payload (array JSON não vazio):**
  ```json
  [
    { "sku_variacao": "CAM-001-U", "estoque": 15, "motivo": "Reposição de estoque" },
    { "sku_variacao": "CAM-002-PM", "estoque": 10 }
  ]
  ```
- **Regras:** `estoque` deve ser inteiro `>= 0` (rejeita `null`, decimais e booleanos); não permite `sku_variacao` duplicado no lote. Se **qualquer** SKU não existir (`ORA-20021`), faz `ROLLBACK` completo de todo o lote e retorna `404`.
- **`200 OK`** · **`400 Bad Request`** · **`404 Not Found`**

---

### 4.4 Customer Service

#### `GET /api/clientes` *(Token)*
Lista todos os clientes ordenados por `id_cliente`. No modo `demo`, retorna apenas `id_cliente` e `nome`.

#### `GET /api/clientes/{id_cliente}` *(Token)*
Busca um cliente pelo ID numérico (`404` se não existir). No modo `demo`, retorna apenas `id_cliente` e `nome`.

#### `POST /api/clientes` *(Token)*
Cadastra um novo cliente com dupla validação (API + Oracle).
- **Sanitização:** remove caracteres não numéricos de `cpf_cnpj` e `telefone`; salva `email` em minúsculas.
- **Validações:** e-mail por regex, telefone BR com DDI `55` (`^55[1-9][0-9]{9,10}$`), CPF (11 dígitos) ou CNPJ (14 dígitos) com dígito verificador (**Módulo 11**) e unicidade de `email`, `cpf_cnpj` e `telefone`.
- **Payload:**
  ```json
  {
    "nome": "Nome do Cliente",
    "email": "usuario@email.com",
    "cpf_cnpj": "52998224725",
    "telefone": "5547999999999"
  }
  ```
- **`201 Created`** · **`400 Bad Request`** · **`409 Conflict`**

#### `PUT /api/clientes/{id_cliente}` *(Token · bloqueado para `demo`)*
Atualiza `email` e/ou `telefone` (ao menos um dos dois é obrigatório), mantendo as validações de formato e unicidade. Não altera `nome` nem `cpf_cnpj`, e não afeta snapshots de pedidos já realizados.
- **`200 OK`** · **`400 Bad Request`** · **`404 Not Found`** · **`409 Conflict`**

#### `DELETE /api/clientes/{id_cliente}` *(Token · bloqueado para `demo`)*
Exclui o cliente. Todos os pedidos antigos permanecem intactos via snapshot (`ON DELETE SET NULL`).
- **`200 OK`** · **`404 Not Found`**

---

### 4.5 Sales Service

#### `GET /api/pedidos` *(Token)*
Lista todos os pedidos a partir da view `VW_PEDIDOS_RESUMO` (mais recentes primeiro). No modo `demo`, omite `email_cliente`, `cpf_cnpj` e `telefone`.

#### `GET /api/pedidos/{id_pedido}` *(Token)*
Retorna o pedido completo: cabeçalho (snapshot do cliente), `itens` (snapshot dos produtos via `VW_PEDIDO_ITENS`) e `historico` cronológico de status. No modo `demo`, omite `email_cliente`, `cpf_cnpj` e `telefone`.
- **`200 OK`** · **`404 Not Found`**

#### `GET /api/pedidos/{id_pedido}/itens` *(Token)*
Retorna os itens do pedido a partir da view `VW_PEDIDO_ITENS` (ordenados por `id_item_pedido`). No modo `demo`, omite `email_cliente`, `cpf_cnpj` e `telefone`.

#### `POST /api/pedidos` *(Token)*
Cria um novo pedido de forma atômica.
- **Identificação do cliente** (ao menos um obrigatório; prioridade: `id_cliente` > `cpf_cnpj` > `email_cliente`).
- **Payload:**
  ```json
  {
    "id_cliente": 1,
    "itens": [
      { "sku_variacao": "CAM-002-PM", "quantidade": 2 }
    ]
  }
  ```
- **Fluxo interno:**
  1. Localiza o cliente (`404` se não existir).
  2. Busca o status inicial `pendente`.
  3. Cria o cabeçalho em `PEDIDO` com o snapshot completo do cliente.
  4. Para cada item (sem SKUs duplicados e `quantidade` inteira `> 0`): trava a variação com `FOR UPDATE`, valida existência (`404`) e saldo (`409`), baixa o estoque via **`prc_ajustar_estoque`** (`VENDA_PEDIDO`) e grava `ITEM_PEDIDO` com snapshot de SKU, nome e preço.
  5. Insere o status inicial `pendente` em `HISTORICO`.
  6. Executa `COMMIT` único (qualquer erro dispara `ROLLBACK`).
- **LGPD (`demo`):** omite `email_cliente` da resposta.
- **`201 Created`** · **`400 Bad Request`** · **`404 Not Found`** · **`409 Conflict`** (estoque insuficiente)

#### `POST /api/pedidos/{id_pedido}/status` *(Token)*
Registra uma nova transição de status em `HISTORICO`. Como a tabela possui PK própria (`id_status_historico`), é possível repetir ou retornar a um status anterior sem perder o histórico.
- **Status válidos (tabela `STATUS`):** `pendente`, `pago`, `faturado`, `enviado`, `entregue`, `cancelado`.
- **Payload:**
  ```json
  {
    "status": "pago",
    "comentario": "Pagamento aprovado via PIX"
  }
  ```
- **`201 Created`** · **`400 Bad Request`** · **`404 Not Found`**