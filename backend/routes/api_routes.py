import time
from datetime import datetime, timedelta, timezone

import jwt
from flask import Blueprint, jsonify, request

from backend.db import execute, pool, query_all
from backend.helpers import (
    API_PASS,
    API_USER,
    ATRIBUTOS_PERMITIDOS,
    DEMO_PASS,
    DEMO_USER,
    EMAIL_REGEX,
    JWT_SECRET,
    LOGIN_FAIL_MAX,
    LOGIN_FAIL_WINDOW,
    TELEFONE_BR_REGEX,
    _agrupar_catalogo,
    _buscar_ids_atributos,
    _get_client_ip,
    _get_current_user,
    _is_demo,
    _limpar_digitos,
    _login_fail_store,
    _rate_limit_lock,
    _validar_cnpj,
    _validar_cpf,
    _validar_payload_produto,
    _verificar_cliente_duplicado,
    _verificar_sku_global_livre,
    require_token,
)

api_bp = Blueprint("api", __name__)


# rotas da api

# health check
@api_bp.get("/api/health")
def health():
    try:
        res = query_all("SELECT 1 AS ok FROM DUAL")
        return jsonify({"status": "online", "db": res[0]["ok"]})
    except Exception as e:
        return jsonify({"status": "erro", "detalhe": str(e)}), 500


# login para gerar token JWT válido por 2h
@api_bp.post("/api/login")
def login():
    ip = _get_client_ip()
    agora = time.monotonic()

    with _rate_limit_lock:
        falhas = _login_fail_store[ip]
        while falhas and (agora - falhas[0]) >= LOGIN_FAIL_WINDOW:
            falhas.popleft()

        if len(falhas) >= LOGIN_FAIL_MAX:
            retry_after = max(1, int(LOGIN_FAIL_WINDOW - (agora - falhas[0])))
            resp = jsonify({
                "erro": f"Muitas tentativas de login falhas. IP bloqueado temporariamente. Tente novamente em {retry_after}s."
            })
            resp.status_code = 429
            resp.headers["Retry-After"] = str(retry_after)
            resp.headers["X-RateLimit-Scope"] = "login-bruteforce"
            return resp

    body = request.get_json(silent=True) or {}
    usuario = body.get("usuario")
    senha = body.get("senha")

    if usuario == API_USER and senha == API_PASS:
        role = "admin"
    elif usuario == DEMO_USER and senha == DEMO_PASS:
        role = "demo"
    else:
        with _rate_limit_lock:
            falhas = _login_fail_store[ip]
            falhas.append(agora)
            restantes = max(0, LOGIN_FAIL_MAX - len(falhas))
        return jsonify({
            "erro": f"Credenciais inválidas. Tentativas restantes antes do bloqueio: {restantes}."
        }), 401

    # Acertou o login: limpa o histórico de falhas desse IP
    with _rate_limit_lock:
        _login_fail_store.pop(ip, None)

    payload = {
        "sub": usuario,
        "role": role,
        "exp": datetime.now(timezone.utc) + timedelta(hours=2),
    }
    token = jwt.encode(payload, JWT_SECRET, algorithm="HS256")
    return jsonify({
        "token": token,
        "tipo": "Bearer",
        "role": role,
        "expira_em": "2h",
    })


# get catalogo. listagem do sect em um json. atributos, variacoes e estoque sao retornados
SQL_CATALOGO_BASE = """
    SELECT
        p.id_produto,
        p.nome          AS nome_produto,
        p.preco,
        p.sku,
        v.id_variacao,
        v.sku_variacao,
        v.estoque,
        a.codigo        AS attr_codigo,
        a.nome          AS attr_nome,
        ia.descricao    AS attr_valor
    FROM PRODUTO p
    JOIN VARIACAO v
        ON v.id_produto = p.id_produto
    LEFT JOIN VARIACAO_ATRIBUTO_INFORMACAO vai
        ON vai.id_variacao = v.id_variacao
    LEFT JOIN INFORMACAO_ATRIBUTO ia
        ON ia.id_informacao = vai.id_informacao
    LEFT JOIN ATRIBUTO a
        ON a.id_atributo = ia.id_atributo
"""


# funcao para retornar o catalogo completo, ordenando pelo id do produto, da variacao e pelo codigo do atributo. 
# ele pega a organização da função _agrupar_catalogo para retornar o json final
@api_bp.get("/api/catalogo")
@require_token
def listar_catalogo():
    sql = SQL_CATALOGO_BASE + " ORDER BY p.id_produto, v.id_variacao, a.codigo"
    return jsonify(_agrupar_catalogo(query_all(sql)))


# rota para pegar informacoes de um produto especifico pela url. no path, precisa de Percent-encoding para caracteres especiais e espaços, como CAMISA%20MARROM = CAMISA MARROM.
@api_bp.get("/api/catalogo/<string:sku>")
@require_token
def buscar_produto_por_sku(sku):
    sku = sku.strip().upper()
    sql = SQL_CATALOGO_BASE + " WHERE UPPER(p.sku) = :sku ORDER BY v.id_variacao, a.codigo"
    rows = query_all(sql, {"sku": sku})

    if not rows:
        return jsonify({"erro": f"Produto com SKU '{sku}' não encontrado."}), 404

    return jsonify(_agrupar_catalogo(rows)[0])


# rota para criar produto e suas variações. caso não venha nenhuma variação no payload, o backend 
# cria uma variação padrão (SKU-U / Tamanho: Único). 
# se por algum motivo essa validação falhar, o banco vai criar a variação padrão também.
@api_bp.post("/api/produtos")
@require_token
def criar_produto():
    dados, erro = _validar_payload_produto(request.get_json(silent=True))
    if erro:
        return jsonify({"erro": erro[0]}), erro[1]

    # Se não vierem variações no payload, o próprio backend define a variação padrão (SKU-U / Tamanho: Único)
    produto_simples = dados["variacoes"] is None
    if produto_simples:
        dados["tem_variacoes"] = ["tamanho"]
        dados["variacoes"] = [{
            "sku_variacao": f"{dados['sku']}-U",
            "atributos": {"tamanho": "Único"},
        }]

    try:
        with pool.acquire() as conn:
            with conn.cursor() as cur:
                erro_sku = _verificar_sku_global_livre(cur, dados["sku"])
                if erro_sku:
                    return jsonify({"erro": erro_sku}), 409

                for var in dados["variacoes"]:
                    erro_var = _verificar_sku_global_livre(cur, var["sku_variacao"])
                    if erro_var:
                        return jsonify({"erro": erro_var}), 409

                map_attr_id = _buscar_ids_atributos(cur, dados["tem_variacoes"])

                id_prod_out = cur.var(int)
                cur.execute(
                    "INSERT INTO PRODUTO (nome, sku, preco) VALUES (:nome, :sku, :preco) RETURNING id_produto INTO :id_out",
                    {"nome": dados["nome"], "sku": dados["sku"], "preco": dados["preco"], "id_out": id_prod_out},
                )
                id_produto = id_prod_out.getvalue()[0]

                # Limpa a variação padrão criada pela trigger do banco para que o backend insira tudo explicitamente
                cur.execute("BEGIN pkg_sku_ctx.g_excluindo_produto := TRUE; END;") # aqui é pro banco não criar a variação no processo, tipo uma gambiarrinha mesmo
                try:
                    cur.execute(
                        """DELETE FROM VARIACAO_ATRIBUTO_INFORMACAO
                           WHERE id_variacao IN (SELECT id_variacao FROM VARIACAO WHERE id_produto = :id_produto)""",
                        {"id_produto": id_produto},
                    )
                    cur.execute("DELETE FROM INFORMACAO_ATRIBUTO WHERE id_produto = :id_produto", {"id_produto": id_produto})
                    cur.execute("DELETE FROM ATRIBUTO_PRODUTO WHERE id_produto = :id_produto", {"id_produto": id_produto})
                    cur.execute("DELETE FROM VARIACAO WHERE id_produto = :id_produto", {"id_produto": id_produto})
                finally:
                    cur.execute("BEGIN pkg_sku_ctx.g_excluindo_produto := FALSE; END;")

                for id_attr in map_attr_id.values():
                    cur.execute(
                        "INSERT INTO ATRIBUTO_PRODUTO (id_produto, id_atributo) VALUES (:id_prod, :id_attr)",
                        {"id_prod": id_produto, "id_attr": id_attr},
                    )

                cache_info = {}
                for var in dados["variacoes"]:
                    id_var_out = cur.var(int)
                    cur.execute(
                        """INSERT INTO VARIACAO (id_produto, sku_variacao)
                           VALUES (:id_prod, :sku_var)
                           RETURNING id_variacao INTO :id_out""",
                        {"id_prod": id_produto, "sku_var": var["sku_variacao"], "id_out": id_var_out},
                    )
                    id_variacao = id_var_out.getvalue()[0]

                    for nome_attr, valor_attr in var["atributos"].items():
                        chave_cache = (nome_attr, valor_attr.lower())
                        if chave_cache not in cache_info:
                            id_info_out = cur.var(int)
                            cur.execute(
                                """INSERT INTO INFORMACAO_ATRIBUTO (descricao, id_produto, id_atributo)
                                   VALUES (:descricao, :id_prod, :id_attr)
                                   RETURNING id_informacao INTO :id_out""",
                                {
                                    "descricao": valor_attr,
                                    "id_prod": id_produto,
                                    "id_attr": map_attr_id[nome_attr],
                                    "id_out": id_info_out,
                                },
                            )
                            cache_info[chave_cache] = id_info_out.getvalue()[0]

                        cur.execute(
                            "INSERT INTO VARIACAO_ATRIBUTO_INFORMACAO (id_variacao, id_informacao) VALUES (:id_var, :id_info)",
                            {"id_var": id_variacao, "id_info": cache_info[chave_cache]},
                        )

            conn.commit()

        mensagem = (
            "Produto criado com variação padrão (Tamanho: Único)."
            if produto_simples
            else "Produto e variações criados com sucesso!"
        )
        return jsonify({
            "mensagem": mensagem,
            "id_produto": id_produto,
            "sku": dados["sku"],
            "qtd_variacoes": len(dados["variacoes"]),
        }), 201

    except LookupError as e:
        return jsonify({"erro": str(e)}), 500
    except Exception as e:
        return jsonify({"erro": str(e)}), 400


# funcao para atualizar produtos na api, produtos ja cadastrados. 
# no payload é necessário enviar todas as variações do produto que já 
# existem e enviar "+ as novas", pq se não apaga as que vc não escrever.
@api_bp.put("/api/produtos/<string:sku_atual>")
@require_token
def atualizar_produto(sku_atual):
    sku_atual = sku_atual.strip().upper()
    dados, erro = _validar_payload_produto(request.get_json(silent=True))
    if erro:
        return jsonify({"erro": erro[0]}), erro[1]

    try:
        with pool.acquire() as conn:
            with conn.cursor() as cur:
                # 1. Localiza o produto pai pelo SKU atual da URL
                cur.execute("SELECT id_produto FROM PRODUTO WHERE UPPER(sku) = :sku", {"sku": sku_atual})
                row_prod = cur.fetchone()
                if not row_prod:
                    return jsonify({"erro": f"Produto com SKU '{sku_atual}' não encontrado."}), 404
                id_produto = row_prod[0]

                # 2. Se o SKU do pai mudou no payload, valida se o novo SKU está livre
                if dados["sku"] != sku_atual:
                    erro_sku = _verificar_sku_global_livre(cur, dados["sku"], ignorar_id_produto=id_produto)
                    if erro_sku:
                        return jsonify({"erro": erro_sku}), 409

                # 3. Atualiza nome, SKU e preço do produto pai
                cur.execute(
                    "UPDATE PRODUTO SET nome = :nome, sku = :sku, preco = :preco WHERE id_produto = :id_prod",
                    {"nome": dados["nome"], "sku": dados["sku"], "preco": dados["preco"], "id_prod": id_produto},
                )

                # Se não vieram variações no JSON, mantém as variações atuais como estão
                if dados["variacoes"] is None:
                    conn.commit()
                    return jsonify({
                        "mensagem": "Dados base do produto atualizados com sucesso!",
                        "id_produto": id_produto,
                        "sku": dados["sku"],
                    }), 200

                map_attr_id = _buscar_ids_atributos(cur, dados["tem_variacoes"])

                # 4. Compara as variações que já existem no banco com as enviadas no JSON
                cur.execute(
                    "SELECT id_variacao, sku_variacao FROM VARIACAO WHERE id_produto = :id_prod",
                    {"id_prod": id_produto},
                )
                vars_existentes = {sku_v: id_v for id_v, sku_v in cur.fetchall()}
                skus_enviados = {v["sku_variacao"] for v in dados["variacoes"]}

                # 5. Remove variações omitidas (travando a Trigger 6 para não recriar SKU-U no meio do PUT)
                skus_para_remover = set(vars_existentes.keys()) - skus_enviados
                if skus_para_remover:
                    cur.execute("BEGIN pkg_sku_ctx.g_excluindo_produto := TRUE; END;")
                    try:
                        for sku_rem in skus_para_remover:
                            id_var_rem = vars_existentes[sku_rem]
                            cur.execute(
                                "DELETE FROM VARIACAO_ATRIBUTO_INFORMACAO WHERE id_variacao = :id_var",
                                {"id_var": id_var_rem},
                            )
                            cur.execute(
                                "DELETE FROM VARIACAO WHERE id_variacao = :id_var",
                                {"id_var": id_var_rem},
                            )
                    finally:
                        cur.execute("BEGIN pkg_sku_ctx.g_excluindo_produto := FALSE; END;")

                # 6. Garante que os atributos informados em 'tem_variacoes' estejam ligados ao produto
                cur.execute(
                    "SELECT id_atributo FROM ATRIBUTO_PRODUTO WHERE id_produto = :id_prod",
                    {"id_prod": id_produto},
                )
                attrs_atuais = {r[0] for r in cur.fetchall()}
                for id_attr in map_attr_id.values():
                    if id_attr not in attrs_atuais:
                        cur.execute(
                            "INSERT INTO ATRIBUTO_PRODUTO (id_produto, id_atributo) VALUES (:id_prod, :id_attr)",
                            {"id_prod": id_produto, "id_attr": id_attr},
                        )

                # 7. Cache dos valores de atributos já cadastrados para este produto
                cur.execute(
                    """SELECT ia.id_informacao, a.codigo, ia.descricao
                       FROM INFORMACAO_ATRIBUTO ia
                       JOIN ATRIBUTO a ON a.id_atributo = ia.id_atributo
                       WHERE ia.id_produto = :id_prod""",
                    {"id_prod": id_produto},
                )
                cache_info = {(cod, desc.lower()): (id_info, desc) for id_info, cod, desc in cur.fetchall()}

                # 8. Mantém variações existentes (trocando apenas os vínculos de atributo) e insere as novas
                for var in dados["variacoes"]:
                    sku_var = var["sku_variacao"]
                    if sku_var in vars_existentes:
                        id_variacao = vars_existentes[sku_var]
                        cur.execute(
                            "DELETE FROM VARIACAO_ATRIBUTO_INFORMACAO WHERE id_variacao = :id_var",
                            {"id_var": id_variacao},
                        )
                    else:
                        erro_var = _verificar_sku_global_livre(cur, sku_var)
                        if erro_var:
                            conn.rollback()
                            return jsonify({"erro": erro_var}), 409

                        id_var_out = cur.var(int)
                        cur.execute(
                            """INSERT INTO VARIACAO (id_produto, sku_variacao)
                               VALUES (:id_prod, :sku_var)
                               RETURNING id_variacao INTO :id_out""",
                            {"id_prod": id_produto, "sku_var": sku_var, "id_out": id_var_out},
                        )
                        id_variacao = id_var_out.getvalue()[0]

                    for nome_attr, valor_attr in var["atributos"].items():
                        cod_attr = ATRIBUTOS_PERMITIDOS[nome_attr]
                        chave_cache = (cod_attr, valor_attr.lower())
                        if chave_cache not in cache_info:
                            id_info_out = cur.var(int)
                            cur.execute(
                                """INSERT INTO INFORMACAO_ATRIBUTO (descricao, id_produto, id_atributo)
                                   VALUES (:descricao, :id_prod, :id_attr)
                                   RETURNING id_informacao INTO :id_out""",
                                {
                                    "descricao": valor_attr,
                                    "id_prod": id_produto,
                                    "id_attr": map_attr_id[nome_attr],
                                    "id_out": id_info_out,
                                },
                            )
                            cache_info[chave_cache] = (id_info_out.getvalue()[0], valor_attr)
                        else:
                            id_info_existente, desc_atual = cache_info[chave_cache]
                            if desc_atual != valor_attr:
                                cur.execute(
                                    "UPDATE INFORMACAO_ATRIBUTO SET descricao = :descricao WHERE id_informacao = :id_info",
                                    {"descricao": valor_attr, "id_info": id_info_existente},
                                )
                                cache_info[chave_cache] = (id_info_existente, valor_attr)

                        cur.execute(
                            "INSERT INTO VARIACAO_ATRIBUTO_INFORMACAO (id_variacao, id_informacao) VALUES (:id_var, :id_info)",
                            {"id_var": id_variacao, "id_info": cache_info[chave_cache][0]},
                        )

                # 9. Remove valores (ex: 'M' antigo) e atributos que ficaram sem nenhuma variação vinculada
                cur.execute(
                    """DELETE FROM INFORMACAO_ATRIBUTO ia
                       WHERE ia.id_produto = :id_prod
                         AND NOT EXISTS (
                             SELECT 1 FROM VARIACAO_ATRIBUTO_INFORMACAO vai
                             WHERE vai.id_informacao = ia.id_informacao
                         )""",
                    {"id_prod": id_produto},
                )
                cur.execute(
                    """DELETE FROM ATRIBUTO_PRODUTO ap
                       WHERE ap.id_produto = :id_prod
                         AND NOT EXISTS (
                             SELECT 1 FROM INFORMACAO_ATRIBUTO ia
                             WHERE ia.id_produto = ap.id_produto
                               AND ia.id_atributo = ap.id_atributo
                         )""",
                    {"id_prod": id_produto},
                )

            conn.commit()

        return jsonify({
            "mensagem": "Produto e variações atualizados com sucesso!",
            "id_produto": id_produto,
            "sku": dados["sku"],
            "qtd_variacoes": len(dados["variacoes"]),
        }), 200

    except LookupError as e:
        return jsonify({"erro": str(e)}), 500
    except Exception as e:
        return jsonify({"erro": str(e)}), 400


# rota para deletar produtos inteiros, incluindo suas variações e atributos relacionados. 
# O histórico de pedidos é preservado via snapshot. O próprio backend faz a sinalização para que 
# o banco não recrie a variação padrão durante a exclusão do produto pai, e exclui todos os 
# registros associados menos pedidos. Da mesma forma que o post de produtos, caso a validação falhe, 
# o banco faz as exclusões dos atributos (ON DELETE CASCADE).
@api_bp.delete("/api/produtos/<string:sku>")
@require_token
def deletar_produto(sku):
    sku = sku.strip().upper()
    try:
        with pool.acquire() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id_produto, nome FROM PRODUTO WHERE UPPER(sku) = :sku",
                    {"sku": sku},
                )
                row = cur.fetchone()
                if not row:
                    return jsonify({"erro": f"Produto com SKU '{sku}' não encontrado."}), 404
                id_produto, nome_produto = row

                # Sinaliza no contexto para a trigger não recriar SKU-U durante a exclusão do produto pai
                cur.execute("BEGIN pkg_sku_ctx.g_excluindo_produto := TRUE; END;")
                try:
                    cur.execute(
                        """DELETE FROM VARIACAO_ATRIBUTO_INFORMACAO
                           WHERE id_variacao IN (SELECT id_variacao FROM VARIACAO WHERE id_produto = :id_prod)""",
                        {"id_prod": id_produto},
                    )
                    cur.execute("DELETE FROM INFORMACAO_ATRIBUTO WHERE id_produto = :id_prod", {"id_prod": id_produto})
                    cur.execute("DELETE FROM ATRIBUTO_PRODUTO WHERE id_produto = :id_prod", {"id_prod": id_produto})
                    cur.execute("DELETE FROM VARIACAO WHERE id_produto = :id_prod", {"id_prod": id_produto})
                    cur.execute("DELETE FROM PRODUTO WHERE id_produto = :id_prod", {"id_prod": id_produto})
                finally:
                    cur.execute("BEGIN pkg_sku_ctx.g_excluindo_produto := FALSE; END;")
            conn.commit()

        return jsonify({
            "mensagem": "Produto excluído com sucesso! Histórico de pedidos preservado via snapshot.",
            "sku": sku,
            "nome_produto": nome_produto,
        }), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 400


# rota para deletar variações específicas de produtos, incluindo seus atributos relacionados.
# O histórico de pedidos é preservado via snapshot. O backend garante que o produto não fique 
# sem variação, criando automaticamente a variação padrão SKU-U (Tamanho: Único) caso seja a última variação do produto.
# caso a validação falhe, o banco recria por si só a variação padrão, que que aqui o BEGIN não avisa o "excluindo_produto = TRUE".
@api_bp.delete("/api/variacoes/<string:sku_variacao>")
@require_token
def deletar_variacao(sku_variacao):
    sku_variacao = sku_variacao.strip().upper()
    try:
        with pool.acquire() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT v.id_variacao, v.id_produto, p.sku
                       FROM VARIACAO v
                       JOIN PRODUTO p ON p.id_produto = v.id_produto
                       WHERE UPPER(v.sku_variacao) = :sku_var""",
                    {"sku_var": sku_variacao},
                )
                row = cur.fetchone()
                if not row:
                    return jsonify({"erro": f"Variação '{sku_variacao}' não encontrada."}), 404

                id_variacao, id_produto, sku_pai = row

                cur.execute(
                    "DELETE FROM VARIACAO_ATRIBUTO_INFORMACAO WHERE id_variacao = :id_var",
                    {"id_var": id_variacao},
                )
                cur.execute(
                    "DELETE FROM VARIACAO WHERE id_variacao = :id_var",
                    {"id_var": id_variacao},
                )
                cur.execute(
                    """DELETE FROM INFORMACAO_ATRIBUTO ia
                       WHERE ia.id_produto = :id_prod
                         AND NOT EXISTS (
                             SELECT 1 FROM VARIACAO_ATRIBUTO_INFORMACAO vai
                             WHERE vai.id_informacao = ia.id_informacao
                         )""",
                    {"id_prod": id_produto},
                )
                cur.execute(
                    """DELETE FROM ATRIBUTO_PRODUTO ap
                       WHERE ap.id_produto = :id_prod
                         AND NOT EXISTS (
                             SELECT 1 FROM INFORMACAO_ATRIBUTO ia
                             WHERE ia.id_produto = ap.id_produto
                               AND ia.id_atributo = ap.id_atributo
                         )""",
                    {"id_prod": id_produto},
                )

                # Backend garante que o produto não fique sem variação
                variacao_padrao_criada = False
                cur.execute(
                    "SELECT COUNT(*) FROM VARIACAO WHERE id_produto = :id_prod",
                    {"id_prod": id_produto},
                )
                qtd_restante = cur.fetchone()[0]

                if qtd_restante == 0:
                    sku_unica = f"{sku_pai}-U"
                    cur.execute("SELECT id_atributo FROM ATRIBUTO WHERE codigo = 'tam'")
                    id_attr_tam = cur.fetchone()[0]

                    id_var_out = cur.var(int)
                    cur.execute(
                        """INSERT INTO VARIACAO (id_produto, sku_variacao, estoque)
                           VALUES (:id_prod, :sku_var, 0)
                           RETURNING id_variacao INTO :id_out""",
                        {"id_prod": id_produto, "sku_var": sku_unica, "id_out": id_var_out},
                    )
                    id_var_nova = id_var_out.getvalue()[0]

                    cur.execute(
                        "INSERT INTO ATRIBUTO_PRODUTO (id_produto, id_atributo) VALUES (:id_prod, :id_attr)",
                        {"id_prod": id_produto, "id_attr": id_attr_tam},
                    )

                    id_info_out = cur.var(int)
                    cur.execute(
                        """INSERT INTO INFORMACAO_ATRIBUTO (descricao, id_produto, id_atributo)
                           VALUES ('Único', :id_prod, :id_attr)
                           RETURNING id_informacao INTO :id_out""",
                        {"id_prod": id_produto, "id_attr": id_attr_tam, "id_out": id_info_out},
                    )
                    id_info_nova = id_info_out.getvalue()[0]

                    cur.execute(
                        """INSERT INTO VARIACAO_ATRIBUTO_INFORMACAO (id_variacao, id_informacao)
                           VALUES (:id_var, :id_info)""",
                        {"id_var": id_var_nova, "id_info": id_info_nova},
                    )
                    variacao_padrao_criada = True
                else:
                    # Detecta se a trigger do banco já recriou a variação padrão SKU-U
                    cur.execute(
                        "SELECT 1 FROM VARIACAO WHERE id_produto = :id_prod AND UPPER(sku_variacao) = :sku_u",
                        {"id_prod": id_produto, "sku_u": f"{sku_pai}-U"},
                    )
                    if cur.fetchone() and qtd_restante == 1 and sku_variacao != f"{sku_pai}-U":
                        variacao_padrao_criada = True

            conn.commit()

        mensagem = "Variação excluída com sucesso! Histórico de pedidos preservado via snapshot."
        if variacao_padrao_criada:
            mensagem += f" Como era a última variação, '{sku_pai}-U' (Tamanho: Único) foi criada automaticamente."

        return jsonify({
            "mensagem": mensagem,
            "sku_pai": sku_pai,
            "sku_variacao": sku_variacao,
            "variacao_padrao_criada": variacao_padrao_criada,
        }), 200

    except Exception as e:
        return jsonify({"erro": str(e)}), 400


# estoque service catalog sla o que, abaixo o select base para pegar o estoque de 
# todas as variações, com o SKU pai e o SKU da variação, além do ID do produto e da variação
SQL_ESTOQUE_BASE = """
    SELECT
        p.id_produto,
        p.sku          AS sku_pai,
        v.id_variacao,
        v.sku_variacao,
        v.estoque
    FROM VARIACAO v
    JOIN PRODUTO p
        ON p.id_produto = v.id_produto
"""


# rota para pegar o estoque de todas as variações, ordenando pelo ID do produto e da variação
@api_bp.get("/api/estoque")
@require_token
def listar_estoque():
    sql = SQL_ESTOQUE_BASE + " ORDER BY p.id_produto, v.id_variacao"
    return jsonify(query_all(sql))


# rota para pegar o estoque de todas as variações de um produto específico, usando o SKU pai como parâmetro na URL 
# (mesmo BO que o endpoint de catálogo, precisa de Percent-encoding para caracteres especiais e 
# espaços, como CAMISA%20MARROM = CAMISA MARROM).
@api_bp.get("/api/estoque/produto/<string:sku_pai>")
@require_token
def estoque_por_sku_pai(sku_pai):
    sku_pai = sku_pai.strip().upper()
    sql = SQL_ESTOQUE_BASE + " WHERE UPPER(p.sku) = :sku_pai ORDER BY v.id_variacao"
    rows = query_all(sql, {"sku_pai": sku_pai})

    if not rows:
        return jsonify({"erro": f"Nenhuma variação encontrada para o SKU pai '{sku_pai}'."}), 404

    return jsonify(rows)


# rota para pegar o estoque de uma variação específica, 
# usando o SKU da variação como parâmetro na URL
# de novo, mesmo BO do Percent-encoding
@api_bp.get("/api/estoque/variacao/<string:sku_variacao>")
@require_token
def estoque_por_sku_variacao(sku_variacao):
    sku_variacao = sku_variacao.strip().upper()
    sql = SQL_ESTOQUE_BASE + " WHERE UPPER(v.sku_variacao) = :sku_variacao"
    rows = query_all(sql, {"sku_variacao": sku_variacao})

    if not rows:
        return jsonify({"erro": f"Variação '{sku_variacao}' não encontrada."}), 404

    return jsonify(rows[0])


# rota para listar o histórico de movimentações de estoque, 
# com filtros opcionais por SKU da variação e tipo de movimentação
# até dá para filtrar por sku pai, mas aí teria que fazer um join com a tabela de produtos, então não fiz.
# muito trampo
# alem disso no modo demo, o backend não retorna o usuário nem o IP de origem, apenas os dados básicos da movimentação
@api_bp.get("/api/estoque/historico")
@require_token
def listar_historico_estoque():
    sku = (request.args.get("sku_variacao") or "").strip().upper()
    tipo = (request.args.get("tipo") or "").strip().upper()

    if _is_demo():
        colunas = """
            id_movimentacao,
            id_variacao,
            sku_variacao,
            estoque_anterior,
            estoque_novo,
            diferenca,
            tipo,
            motivo,
            dt_movimentacao
        """
    else:
        colunas = """
            id_movimentacao,
            id_variacao,
            sku_variacao,
            estoque_anterior,
            estoque_novo,
            diferenca,
            tipo,
            usuario,
            ip_origem,
            motivo,
            dt_movimentacao
        """

    sql = f"SELECT {colunas} FROM MOVIMENTACAO_ESTOQUE WHERE 1 = 1"
    params = {}
    if sku:
        sql += " AND UPPER(sku_variacao) = :sku"
        params["sku"] = sku
    if tipo:
        sql += " AND UPPER(tipo) = :tipo"
        params["tipo"] = tipo

    sql += " ORDER BY dt_movimentacao DESC, id_movimentacao DESC FETCH FIRST 200 ROWS ONLY"
    return jsonify(query_all(sql, params))


# rota para atualizar o estoque de uma ou mais variações em massa
# nessa rota, ao atualizar o estoque, o backend registra automaticamente a movimentação de estoque na tabela MOVIMENTACAO_ESTOQUE
# pensei em fazer essa validação de movimentação de estoque pelo backend também como fallback, porém, isso teria de criar alguma 
# trigger no banco e enviar o IP do usuário para o banco, então achei melhor deixar só no backend mesmo, já que de qualquer forma 
# o backend precisaria enviar os dados para o banco. porém, é uma boa ideia pensar numa forma de criar algum trigger pelo próprio
# banco fazer esse trabalho, mas no momento não é necessário. 

# atualização: nessa rota, a própria procedure prc_ajustar_estoque trava a linha registra o log em
# MOVIMENTACAO_ESTOQUE com usuário e IP do JWT/HTTP direto da função do banco
# se alguém alterar o estoque direto via SQL fora da API, a trigger trg_variacao_audit_estoque captura automaticamente.
@api_bp.post("/api/estoque")
@require_token
def atualizar_estoque():
    body = request.get_json(silent=True)
    if not isinstance(body, list) or not body:
        return jsonify({
            "erro": "Envie uma lista JSON de objetos. Ex: [{'sku_variacao': 'CAM-001-U', 'estoque': 10}]"
        }), 400

    itens_validados = []
    skus_vistos = set()

    for i, item in enumerate(body, start=1):
        if not isinstance(item, dict):
            return jsonify({"erro": f"Item #{i} inválido: esperado um objeto JSON."}), 400

        sku_var = (item.get("sku_variacao") or "").strip().upper()
        estoque = item.get("estoque")
        motivo = (item.get("motivo") or "").strip() or None

        if not sku_var:
            return jsonify({"erro": f"Item #{i}: 'sku_variacao' é obrigatório."}), 400
        if sku_var in skus_vistos:
            return jsonify({"erro": f"Item #{i}: 'sku_variacao' duplicado no payload: '{sku_var}'."}), 400
        skus_vistos.add(sku_var)

        if estoque is None or not isinstance(estoque, int) or isinstance(estoque, bool) or estoque < 0:
            return jsonify({
                "erro": f"Item '{sku_var}': 'estoque' deve ser um número inteiro maior ou igual a 0."
            }), 400

        itens_validados.append({"sku_variacao": sku_var, "estoque": estoque, "motivo": motivo})

    try:
        with pool.acquire() as conn:
            with conn.cursor() as cur:
                atualizados = []
                usuario = _get_current_user()
                ip_origem = _get_client_ip()

                for item in itens_validados:
                    est_ant_out = cur.var(int)
                    try:
                        cur.callproc(
                            "prc_ajustar_estoque",
                            [
                                item["sku_variacao"],
                                item["estoque"],
                                "AJUSTE_MANUAL",
                                usuario,
                                ip_origem,
                                item["motivo"] or "Atualização via API /api/estoque",
                                est_ant_out,
                            ],
                        )
                    except Exception as err:
                        err_msg = str(err)
                        conn.rollback()
                        if "ORA-20021" in err_msg:
                            return jsonify({
                                "erro": f"Variação '{item['sku_variacao']}' não encontrada. Nenhuma atualização foi aplicada."
                            }), 404
                        return jsonify({"erro": err_msg}), 400

                    atualizados.append({
                        "sku_variacao": item["sku_variacao"],
                        "estoque_anterior": est_ant_out.getvalue(),
                        "estoque": item["estoque"],
                    })

            conn.commit()

        return jsonify({
            "mensagem": "Estoque atualizado com sucesso!",
            "qtd_atualizados": len(atualizados),
            "itens": atualizados,
        }), 200

    except Exception as e:
        return jsonify({"erro": str(e)}), 400


# get para pegar todos os clientes cadastrados. no modo demo, só retorna o id_cliente e o nome, sem expor dados sensíveis como email, cpf/cnpj e telefone.
@api_bp.get("/api/clientes")
@require_token
def listar_clientes():
    if _is_demo():
        sql = "SELECT id_cliente, nome FROM CLIENTE ORDER BY id_cliente"
    else:
        sql = "SELECT id_cliente, nome, email, cpf_cnpj, telefone FROM CLIENTE ORDER BY id_cliente"
    return jsonify(query_all(sql))


# mesma coisa do anterior mas so pega um cliente especifico pelo id dele, no modo demo, só retorna o id_cliente e o nome, sem expor dados sensíveis como email, cpf/cnpj e telefone.
@api_bp.get("/api/clientes/<int:id_cliente>")
@require_token
def buscar_cliente(id_cliente):
    if _is_demo():
        sql = "SELECT id_cliente, nome FROM CLIENTE WHERE id_cliente = :id_cliente"
    else:
        sql = """
            SELECT id_cliente, nome, email, cpf_cnpj, telefone
            FROM CLIENTE
            WHERE id_cliente = :id_cliente
        """
    rows = query_all(sql, {"id_cliente": id_cliente})
    if not rows:
        return jsonify({"erro": f"Cliente #{id_cliente} não encontrado."}), 404
    return jsonify(rows[0])


# rota para criar um novo cliente, com validação de campos obrigatórios, email, telefone e CPF/CNPJ.
@api_bp.post("/api/clientes")
@require_token
def criar_cliente():
    body = request.get_json(silent=True) or {}
    nome = (body.get("nome") or "").strip()
    email = (body.get("email") or "").strip().lower()
    cpf_cnpj = _limpar_digitos(body.get("cpf_cnpj"))
    telefone = _limpar_digitos(body.get("telefone"))

    if not nome or not email or not cpf_cnpj or not telefone:
        return jsonify({
            "erro": "Campos obrigatórios: nome, email, cpf_cnpj, telefone."
        }), 400

    if not EMAIL_REGEX.match(email):
        return jsonify({"erro": "Campo 'email' inválido. Ex: usuario@email.com"}), 400

    if not TELEFONE_BR_REGEX.match(telefone):
        return jsonify({
            "erro": "Campo 'telefone' inválido. Use o padrão brasileiro com DDI 55 (ex: 5547999999999)."
        }), 400

    if len(cpf_cnpj) == 11:
        if not _validar_cpf(cpf_cnpj):
            return jsonify({"erro": "CPF inválido."}), 400
    elif len(cpf_cnpj) == 14:
        if not _validar_cnpj(cpf_cnpj):
            return jsonify({"erro": "CNPJ inválido."}), 400
    else:
        return jsonify({"erro": "CPF/CNPJ deve conter 11 (CPF) ou 14 (CNPJ) dígitos numéricos."}), 400

    try:
        with pool.acquire() as conn:
            with conn.cursor() as cur:
                erro_dup = _verificar_cliente_duplicado(
                    cur, email=email, cpf_cnpj=cpf_cnpj, telefone=telefone
                )
                if erro_dup:
                    return jsonify({"erro": erro_dup}), 409

                id_cli_out = cur.var(int)
                cur.execute(
                    """INSERT INTO CLIENTE (nome, email, cpf_cnpj, telefone)
                       VALUES (:nome, :email, :cpf_cnpj, :telefone)
                       RETURNING id_cliente INTO :id_out""",
                    {
                        "nome": nome,
                        "email": email,
                        "cpf_cnpj": cpf_cnpj,
                        "telefone": telefone,
                        "id_out": id_cli_out,
                    },
                )
                id_cliente = id_cli_out.getvalue()[0]
            conn.commit()

        return jsonify({
            "mensagem": "Cliente criado com sucesso!",
            "id_cliente": id_cliente,
            "nome": nome,
            "email": email,
            "cpf_cnpj": cpf_cnpj,
            "telefone": telefone,
        }), 201

    except Exception as e:
        return jsonify({"erro": str(e)}), 400


# rota para atualizar os dados de um cliente existente, com validação de campos obrigatórios, email, telefone e CPF/CNPJ.
@api_bp.put("/api/clientes/<int:id_cliente>")
@require_token
def atualizar_cliente(id_cliente):
    body = request.get_json(silent=True) or {}
    email_raw = body.get("email")
    telefone_raw = body.get("telefone")

    if email_raw is None and telefone_raw is None:
        return jsonify({
            "erro": "Informe ao menos um campo para atualizar: 'email' ou 'telefone'."
        }), 400

    campos_update = []
    params = {"id_cliente": id_cliente}

    if email_raw is not None:
        email = str(email_raw).strip().lower()
        if not EMAIL_REGEX.match(email):
            return jsonify({"erro": "Campo 'email' inválido. Ex: usuario@email.com"}), 400
        campos_update.append("email = :email")
        params["email"] = email

    if telefone_raw is not None:
        telefone = _limpar_digitos(telefone_raw)
        if not TELEFONE_BR_REGEX.match(telefone):
            return jsonify({
                "erro": "Campo 'telefone' inválido. Use o padrão brasileiro com DDI 55 (ex: 5547999999999)."
            }), 400
        campos_update.append("telefone = :telefone")
        params["telefone"] = telefone

    try:
        with pool.acquire() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id_cliente FROM CLIENTE WHERE id_cliente = :id_cliente",
                    {"id_cliente": id_cliente},
                )
                if not cur.fetchone():
                    return jsonify({"erro": f"Cliente #{id_cliente} não encontrado."}), 404

                erro_dup = _verificar_cliente_duplicado(
                    cur,
                    email=params.get("email"),
                    telefone=params.get("telefone"),
                    ignorar_id_cliente=id_cliente,
                )
                if erro_dup:
                    return jsonify({"erro": erro_dup}), 409

                cur.execute(
                    f"UPDATE CLIENTE SET {', '.join(campos_update)} WHERE id_cliente = :id_cliente",
                    params,
                )

                cur.execute(
                    "SELECT id_cliente, nome, email, cpf_cnpj, telefone FROM CLIENTE WHERE id_cliente = :id_cliente",
                    {"id_cliente": id_cliente},
                )
                id_cli, nome, email_db, cpf_cnpj, tel_db = cur.fetchone()
            conn.commit()

        return jsonify({
            "mensagem": "Cliente atualizado com sucesso!",
            "id_cliente": id_cli,
            "nome": nome,
            "email": email_db,
            "cpf_cnpj": cpf_cnpj,
            "telefone": tel_db,
        }), 200

    except Exception as e:
        return jsonify({"erro": str(e)}), 400


# rota para deletar um cliente existente, preservando o histórico de pedidos via snapshot no banco.
@api_bp.delete("/api/clientes/<int:id_cliente>")
@require_token
def deletar_cliente(id_cliente):
    try:
        with pool.acquire() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT nome FROM CLIENTE WHERE id_cliente = :id_cli",
                    {"id_cli": id_cliente},
                )
                row = cur.fetchone()
                if not row:
                    return jsonify({"erro": f"Cliente #{id_cliente} não encontrado."}), 404

                cur.execute("DELETE FROM CLIENTE WHERE id_cliente = :id_cli", {"id_cli": id_cliente})
            conn.commit()

        return jsonify({
            "mensagem": "Cliente excluído com sucesso! Histórico de pedidos preservado via snapshot.",
            "id_cliente": id_cliente,
            "nome": row[0],
        }), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 400


# rota para listar todos os pedidos, com resumo das informações, sem expor dados sensíveis do cliente no modo demo
@api_bp.get("/api/pedidos")
@require_token
def listar_pedidos():
    if _is_demo():
        sql = """
            SELECT id_pedido, id_cliente, nome_cliente, dt_pedido,
                   qtd_total_itens, valor_total, status_atual
            FROM VW_PEDIDOS_RESUMO
            ORDER BY id_pedido DESC
        """
    else:
        sql = "SELECT * FROM VW_PEDIDOS_RESUMO ORDER BY id_pedido DESC"
    return jsonify(query_all(sql))


# rota para buscar um pedido específico pelo ID, retornando o resumo do pedido, os itens e o histórico de status, sem expor dados sensíveis do cliente no modo demo
@api_bp.get("/api/pedidos/<int:id_pedido>")
@require_token
def buscar_pedido_completo(id_pedido):
    if _is_demo():
        sql_resumo = """
            SELECT id_pedido, id_cliente, nome_cliente, dt_pedido,
                   qtd_total_itens, valor_total, status_atual
            FROM VW_PEDIDOS_RESUMO
            WHERE id_pedido = :id_pedido
        """
    else:
        sql_resumo = "SELECT * FROM VW_PEDIDOS_RESUMO WHERE id_pedido = :id_pedido"

    resumo = query_all(sql_resumo, {"id_pedido": id_pedido})
    if not resumo:
        return jsonify({"erro": f"Pedido #{id_pedido} não encontrado."}), 404

    itens = query_all(
        """SELECT id_item_pedido, id_variacao, sku_variacao, nome_produto,
                  quantidade, preco_unitario, subtotal
           FROM VW_PEDIDO_ITENS
           WHERE id_pedido = :id_pedido
           ORDER BY id_item_pedido""",
        {"id_pedido": id_pedido},
    )
    historico = query_all(
        """SELECT h.id_status_historico, s.codigo, s.nome AS status,
                  h.dt_atualizacao, h.comentario
           FROM HISTORICO h
           JOIN STATUS s ON s.id_status = h.id_status
           WHERE h.id_pedido = :id_pedido
           ORDER BY h.dt_atualizacao ASC, h.id_status_historico ASC""",
        {"id_pedido": id_pedido},
    )

    pedido = dict(resumo[0])
    pedido["itens"] = itens
    pedido["historico"] = historico
    return jsonify(pedido)


# rota para retornar todos os itens que um pedido possui certinho
@api_bp.get("/api/pedidos/<int:id_pedido>/itens")
@require_token
def listar_itens_pedido(id_pedido):
    if _is_demo():
        sql = """
            SELECT id_pedido, id_cliente, nome_cliente, dt_pedido,
                   id_item_pedido, id_variacao, sku_variacao, nome_produto,
                   quantidade, preco_unitario, subtotal
            FROM VW_PEDIDO_ITENS
            WHERE id_pedido = :id_pedido
            ORDER BY id_item_pedido
        """
    else:
        sql = "SELECT * FROM VW_PEDIDO_ITENS WHERE id_pedido = :id_pedido ORDER BY id_item_pedido"
    return jsonify(query_all(sql, {"id_pedido": id_pedido}))


# rota para criar um novo pedido, adicionando o cliente e os itens do pedido
# no banco, todos os dados do cliente e dos itens do pedido são gravados no 
# próprio pedido, assim preservando o histórico do pedido mesmo que o cliente 
# ou os produtos sejam alterados ou excluídos posteriormente.
@api_bp.post("/api/pedidos")
@require_token
def criar_pedido():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"erro": "JSON inválido. Envie um objeto JSON."}), 400

    id_cliente = body.get("id_cliente")
    email_cliente = str(body.get("email_cliente") or "").strip().lower()
    cpf_cnpj = _limpar_digitos(body.get("cpf_cnpj"))
    itens = body.get("itens")

    if not id_cliente and not email_cliente and not cpf_cnpj:
        return jsonify({
            "erro": "Informe 'id_cliente' (ou 'email_cliente' / 'cpf_cnpj') para identificar o cliente."
        }), 400

    if id_cliente is not None and (not isinstance(id_cliente, int) or isinstance(id_cliente, bool)):
        return jsonify({"erro": "O campo 'id_cliente' deve ser um número inteiro."}), 400

    if not isinstance(itens, list) or not itens:
        return jsonify({"erro": "Informe ao menos um item em 'itens'."}), 400

    itens_validados = []
    skus_vistos = set()
    for i, item in enumerate(itens, start=1):
        if not isinstance(item, dict):
            return jsonify({"erro": f"Item #{i} inválido."}), 400

        sku_var = str(item.get("sku_variacao") or "").strip().upper()
        qtd = item.get("quantidade")

        if not sku_var:
            return jsonify({"erro": f"Item #{i}: 'sku_variacao' é obrigatório."}), 400
        if sku_var in skus_vistos:
            return jsonify({"erro": f"Item #{i}: 'sku_variacao' duplicado no pedido: '{sku_var}'."}), 400
        skus_vistos.add(sku_var)

        if qtd is None or not isinstance(qtd, int) or isinstance(qtd, bool) or qtd <= 0:
            return jsonify({"erro": f"Item '{sku_var}': 'quantidade' deve ser um inteiro maior que 0."}), 400

        itens_validados.append({"sku_variacao": sku_var, "quantidade": qtd})

    try:
        with pool.acquire() as conn:
            with conn.cursor() as cur:
                # 1. Localiza o cliente (trazendo todos os campos para o snapshot)
                if id_cliente:
                    cur.execute(
                        """SELECT id_cliente, nome, email, cpf_cnpj, telefone
                           FROM CLIENTE WHERE id_cliente = :id_cli""",
                        {"id_cli": id_cliente},
                    )
                elif cpf_cnpj:
                    cur.execute(
                        """SELECT id_cliente, nome, email, cpf_cnpj, telefone
                           FROM CLIENTE WHERE cpf_cnpj = :cpf""",
                        {"cpf": cpf_cnpj},
                    )
                else:
                    cur.execute(
                        """SELECT id_cliente, nome, email, cpf_cnpj, telefone
                           FROM CLIENTE WHERE LOWER(email) = :email""",
                        {"email": email_cliente},
                    )

                row_cli = cur.fetchone()
                if not row_cli:
                    return jsonify({
                        "erro": "Cliente não encontrado. Cadastre em POST /api/clientes antes de criar o pedido."
                    }), 404
                id_cli_db, nome_cli, email_cli, cpf_cli, tel_cli = row_cli

                # 2. Busca status inicial 'pendente'
                cur.execute("SELECT id_status FROM STATUS WHERE codigo = 'pendente'")
                row_status = cur.fetchone()
                if not row_status:
                    return jsonify({"erro": "Status inicial 'pendente' não cadastrado na tabela STATUS."}), 500
                id_status_inicial = row_status[0]

                # 3. Cria o cabeçalho do pedido com snapshot do cliente
                id_ped_out = cur.var(int)
                cur.execute(
                    """INSERT INTO PEDIDO (
                           id_cliente, cliente_nome, cliente_email, cliente_cpf_cnpj, cliente_telefone
                       ) VALUES (
                           :id_cli, :nome, :email, :cpf, :tel
                       ) RETURNING id_pedido INTO :id_out""",
                    {
                        "id_cli": id_cli_db,
                        "nome": nome_cli,
                        "email": email_cli,
                        "cpf": cpf_cli,
                        "tel": tel_cli,
                        "id_out": id_ped_out,
                    },
                )
                id_pedido = id_ped_out.getvalue()[0]

                # 4. Valida estoque (FOR UPDATE), baixa via procedure prc_ajustar_estoque e grava ITEM_PEDIDO com snapshot
                valor_total = 0.0
                usuario = _get_current_user()
                ip_origem = _get_client_ip()

                for item in itens_validados:
                    cur.execute(
                        """SELECT v.id_variacao, v.estoque, p.preco, v.sku_variacao, p.nome
                           FROM VARIACAO v
                           JOIN PRODUTO p ON p.id_produto = v.id_produto
                           WHERE UPPER(v.sku_variacao) = :sku_var
                           FOR UPDATE""",
                        {"sku_var": item["sku_variacao"]},
                    )
                    row_var = cur.fetchone()
                    if not row_var:
                        conn.rollback()
                        return jsonify({"erro": f"Variação '{item['sku_variacao']}' não encontrada."}), 404

                    id_variacao, estoque_atual, preco_atual, sku_var_db, nome_prod_db = row_var
                    if estoque_atual < item["quantidade"]:
                        conn.rollback()
                        return jsonify({
                            "erro": f"Estoque insuficiente para '{item['sku_variacao']}'. Disponível: {estoque_atual}, solicitado: {item['quantidade']}."
                        }), 409

                    est_ant_out = cur.var(int)
                    cur.callproc(
                        "prc_ajustar_estoque",
                        [
                            sku_var_db,
                            estoque_atual - item["quantidade"],
                            "VENDA_PEDIDO",
                            usuario,
                            ip_origem,
                            f"Baixa automática pelo pedido #{id_pedido}",
                            est_ant_out,
                        ],
                    )

                    cur.execute(
                        """INSERT INTO ITEM_PEDIDO (
                               id_variacao, id_pedido, sku_variacao, nome_produto, quantidade, preco_unitario
                           ) VALUES (
                               :id_var, :id_ped, :sku_var, :nome_prod, :qtd, :preco
                           )""",
                        {
                            "id_var": id_variacao,
                            "id_ped": id_pedido,
                            "sku_var": sku_var_db,
                            "nome_prod": nome_prod_db,
                            "qtd": item["quantidade"],
                            "preco": preco_atual,
                        },
                    )
                    valor_total += float(preco_atual) * item["quantidade"]

                # 5. Grava o status inicial no HISTORICO
                cur.execute(
                    """INSERT INTO HISTORICO (id_status, id_pedido, comentario)
                       VALUES (:id_status, :id_ped, :comentario)""",
                    {
                        "id_status": id_status_inicial,
                        "id_ped": id_pedido,
                        "comentario": "Pedido criado via API.",
                    },
                )

            conn.commit()

        resposta = {
            "mensagem": "Pedido criado com sucesso!",
            "id_pedido": id_pedido,
            "id_cliente": id_cli_db,
            "nome_cliente": nome_cli,
            "status_atual": "Pendente",
            "valor_total": round(valor_total, 2),
        }
        if not _is_demo():
            resposta["email_cliente"] = email_cli

        return jsonify(resposta), 201

    except Exception as e:
        return jsonify({"erro": str(e)}), 400


# rota para atualização dos status dos pedidos certinho
@api_bp.post("/api/pedidos/<int:id_pedido>/status")
@require_token
def atualizar_status_pedido(id_pedido):
    body = request.get_json(silent=True) or {}
    codigo_status = (body.get("status") or "").strip().lower()
    comentario = (body.get("comentario") or "").strip() or None

    if not codigo_status:
        return jsonify({
            "erro": "Campo obrigatório: 'status' (ex: 'pago', 'faturado', 'enviado', 'entregue', 'cancelado')."
        }), 400

    try:
        with pool.acquire() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id_pedido FROM PEDIDO WHERE id_pedido = :id_ped", {"id_ped": id_pedido})
                if not cur.fetchone():
                    return jsonify({"erro": f"Pedido #{id_pedido} não encontrado."}), 404

                cur.execute("SELECT id_status, nome FROM STATUS WHERE LOWER(codigo) = :cod", {"cod": codigo_status})
                row_status = cur.fetchone()
                if not row_status:
                    return jsonify({"erro": f"Status '{codigo_status}' inválido ou não cadastrado."}), 400
                id_status, nome_status = row_status

                cur.execute(
                    """INSERT INTO HISTORICO (id_status, id_pedido, comentario)
                       VALUES (:id_status, :id_ped, :comentario)""",
                    {"id_status": id_status, "id_ped": id_pedido, "comentario": comentario},
                )

            conn.commit()

        return jsonify({
            "mensagem": "Status do pedido atualizado com sucesso!",
            "id_pedido": id_pedido,
            "status_atual": nome_status,
            "comentario": comentario,
        }), 201

    except Exception as e:
        return jsonify({"erro": str(e)}), 400