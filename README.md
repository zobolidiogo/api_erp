# E-Commerce & ERP Integrator API

![Python](https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-000000?style=for-the-badge&logo=flask&logoColor=white)
![Oracle Database](https://img.shields.io/badge/Oracle_Autonomous_DB_26ai-F80000?style=for-the-badge&logo=oracle&logoColor=white)
![OCI](https://img.shields.io/badge/Oracle_Cloud_(OCI)-F80000?style=for-the-badge&logo=oracle&logoColor=white)
![JWT](https://img.shields.io/badge/JWT-000000?style=for-the-badge&logo=jsonwebtokens&logoColor=white)
![JavaScript](https://img.shields.io/badge/JavaScript-F7DF1E?style=for-the-badge&logo=javascript&logoColor=black)

Plataforma de integração **E-Commerce & ERP** com API RESTful completa, painel de gerenciamento (Dashboard), documentação interativa estilo Swagger/ReadMe e camada de persistência blindada em **Oracle Autonomous Database 26ai**.

Live: https://api-erp.zobolidiogo.com/

---

## O Desafio

Modelar e implementar uma API RESTful de e-commerce que fosse além do CRUD básico, resolvendo problemas reais de integração com ERPs:

- **Unicidade global de SKUs** entre produtos pais e variações (sem conflito entre maiúsculas e minúsculas).
- **Integridade de histórico comercial** mesmo após exclusão de clientes, produtos ou variações.
- **Auditoria confiável de estoque**, capturando tanto alterações feitas via API (com usuário do JWT e IP real do cliente) quanto alterações feitas diretamente no banco via SQL.
- **Dupla validação** (Backend Flask + Constraints, Triggers e Stored Procedure no Oracle) para impedir dados inválidos por qualquer porta de entrada.

---

## A Solução

Arquitetura modular em **Python/Flask** conectada ao **Oracle Autonomous Database 26ai** via `python-oracledb` (com pool de conexões e bind variables em todas as queries). O projeto entrega:

- **API RESTful** organizada em domínios (`API Gateway`, `Catalog Service`, `Stock Service`, `Customer Service` e `Sales Service`).
- **Documentação Interativa** em `/` com playground de requisições ao vivo, gerador de código em 6 linguagens (Bash, CMD, PowerShell, Python, JS e PHP) e preenchimento automático do token JWT.
- **Dashboard Web** em `/dashboard` para visualização de pedidos, produtos, clientes e movimentações de estoque.
- **Modo Demonstração (LGPD)** para portfólio, permitindo explorar a API com segurança sem expor dados sensíveis.

---

## Funcionalidades Principais

### API Gateway & Segurança

- Autenticação **JWT (HS256)** com validade de 2 horas via `POST /api/login`.
- Proteção contra força bruta: bloqueio temporário por **15 minutos** após **5 tentativas falhas** de login por IP.
- **Rate Limit (HTTP 429):** `60 req/min` por IP e `300 req/min` global na API inteira.
- **Conta Demo (`user` / `user`):** acesso `GET` liberado, limite de **10 `POST`s/hora por IP**, bloqueio de `PUT`/`DELETE` (`403 Forbidden`) e omissão de dados sensíveis (`email`, `cpf_cnpj`, `telefone`, `usuario` e `ip_origem`).
- Handlers customizados para `404`, `405` e `500` devolvendo JSON nas rotas `/api/*` e página HTML amigável (`erro.html`) nas rotas do navegador.

### Catalog Service (Produtos & Variações)

- Produtos simples (sem variações no payload) ganham automaticamente a variação padrão `SKU-U` (`Tamanho: Único`) tanto pelo backend quanto por trigger no Oracle.
- Produtos com variações aceitam `cor` e/ou `tamanho` (extensível diretamente na tabela `ATRIBUTO`).
- **SKU case-insensitive** (sempre salvo em maiúsculas), **único globalmente** entre `PRODUTO` e `VARIACAO` e **sem barra (`/`)** para não quebrar as rotas de URL.
- `PUT /api/produtos/{sku_atual}` faz atualização inteligente: preserva `id_variacao` e saldo de estoque das variações mantidas, corrige atributos (ex.: `M` → `P`), remove variações omitidas sem disparar recriação fantasma de `SKU-U` e limpa valores órfãos.
- Exclusão de produto limpa toda a árvore (`ON DELETE CASCADE`) e exclusão da última variação recria automaticamente `SKU-U`.

### Stock Service (Estoque & Auditoria Imutável)

- Consulta de estoque geral, por SKU pai ou por variação.
- Atualização em lote atômica via `POST /api/estoque` (se qualquer SKU não existir, faz `ROLLBACK` completo).
- Toda alteração da API (inclusive baixa automática de pedidos) passa pela Stored Procedure **`prc_ajustar_estoque`**, que trava a linha com `FOR UPDATE` e registra o log em `MOVIMENTACAO_ESTOQUE`.
- Qualquer `UPDATE` direto via SQL na tabela `VARIACAO` é capturado pela trigger **`trg_variacao_audit_estoque`** como `AJUSTE_BANCO`, usando `SYS_CONTEXT('USERENV', 'SESSION_USER')` e `IP_ADDRESS` — sem duplicar logs quando a alteração vem da procedure.
- Histórico consultável em `GET /api/estoque/historico` (até as 200 movimentações mais recentes, com filtros por `sku_variacao` e `tipo`).

### Customer Service (Clientes)

- Cadastro com validação dupla (API + Oracle) de e-mail (sempre em minúsculas), telefone brasileiro com DDI `55` e dígito verificador de **CPF (11 dígitos)** / **CNPJ (14 dígitos)** pelo algoritmo **Módulo 11**.
- Atualização de `email` e/ou `telefone` preservando unicidade.
- Exclusão de cliente mantém todos os pedidos intactos via **snapshot** (`ON DELETE SET NULL`).

### Sales Service (Pedidos & Histórico)

- Criação de pedido identificando o cliente por `id_cliente`, `cpf_cnpj` ou `email_cliente`.
- Grava **snapshot** completo dos dados do cliente em `PEDIDO` e dos itens (`sku_variacao`, `nome_produto`, `preco_unitario`) em `ITEM_PEDIDO`.
- Baixa de estoque atômica via `prc_ajustar_estoque` (`VENDA_PEDIDO`) e criação do status inicial `pendente` em `HISTORICO`.
- Tabela `HISTORICO` possui PK própria (`id_status_historico`), permitindo que um pedido retorne a um status anterior preservando toda a linha do tempo.

---

## Arquitetura Técnica & Segurança no Oracle 26ai

### Separação de Schemas (Menor Privilégio)

- **`ecommerce_owner` (`NO AUTHENTICATION`):** dono físico das tabelas, views, índices, package, procedure e triggers.
- **`ecommerce_app`:** usuário exclusivo da aplicação Flask, acessando apenas via `SYNONYM` e com privilégios estritos:
  - `SELECT` apenas em `ATRIBUTO`, `STATUS`, `MOVIMENTACAO_ESTOQUE` e nas 3 views (`VW_CATALOGO_VARIACOES`, `VW_PEDIDO_ITENS`, `VW_PEDIDOS_RESUMO`).
  - `SELECT, INSERT` em `PEDIDO`, `ITEM_PEDIDO` e `HISTORICO` (sem `UPDATE` nem `DELETE`).
  - `EXECUTE` em `pkg_sku_ctx` e `prc_ajustar_estoque`.
  - Mesmo com a credencial da aplicação comprometida, não é possível apagar/adulterar pedidos antigos nem forjar registros de auditoria.

### Bind Variables & Proteção contra SQL Injection

- Todas as queries no backend utilizam **bind variables** do `python-oracledb` (`:sku`, `:id_pedido`, `:email`, etc.).

---

## Documentação Complementar

- **[`diagrama.md`](diagrama.md):** Diagrama ER completo, dicionário de dados, constraints, índices, package de contexto, as 7 triggers, procedure `prc_ajustar_estoque`, views e matriz de permissões.
- **[`api.md`](api.md):** Referência detalhada de cada endpoint, regras de negócio, validações, exemplos de payload e respostas HTTP.
- **[`diagrama.pdf`](diagrama.pdf):** Diagrama visual base da modelagem relacional.

---

## Estrutura de Arquivos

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
│   ├── __init__.py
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

---

## Como Reproduzir o Projeto

### Pré-requisitos

- Python 3.10+
- Instância Oracle Autonomous Database 26ai (ou Oracle 21c/23ai)

### 1. Clone o repositório

```bash
git clone https://github.com/zobolidiogo/api_erp.git
cd api_erp
```

### 2. Configure o Banco de Dados

Execute o `schema.sql` conectado como `ADMIN` (ou usuário com privilégio para criar schemas/objetos) para criar `ecommerce_owner`, `ecommerce_app`, tabelas, índices, seeds, package, 7 triggers, procedure `prc_ajustar_estoque`, views, grants e sinônimos.

### 3. Configure o arquivo `.env`

Crie um arquivo `.env` na raiz do projeto com as credenciais do banco (`db.py`) e da API:

```env
JWT_SECRET=sua_chave_jwt_segura
API_USER=admin
API_PASS=sua_senha_admin
```

> O arquivo `.env` é ignorado pelo Git e nunca deve ser versionado.

### 4. Instale as dependências e execute

```bash
python -m venv venv
source venv/bin/activate  # Linux/macOS (no Windows: venv\Scripts\activate)
pip install -r requirements.txt
python main.py
```

- **Documentação interativa:** `http://127.0.0.1:5000/`
- **Dashboard:** `http://127.0.0.1:5000/dashboard`

Em produção (Gunicorn):

```bash
gunicorn main:app
```

---

## Tecnologias Utilizadas

- **Backend:** Python, Flask, Blueprints, PyJWT, `python-dotenv`, Gunicorn
- **Database:** Oracle Autonomous Database 26ai, `python-oracledb`, PL/SQL (Package, Triggers, Compound Triggers e Stored Procedure)
- **Frontend:** HTML5, CSS3, JavaScript, Jinja2
- **Infraestrutura:** Oracle Cloud Infrastructure (OCI)

---

## Contato

**Diogo Zoboli**

- GitHub: https://github.com/zobolidiogo
- LinkedIn: https://linkedin.com/in/zobolidiogo

---

⭐ Se este projeto foi interessante para você, considere dar uma estrela no repositório.
