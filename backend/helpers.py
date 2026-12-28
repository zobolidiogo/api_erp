import math
import os
import re
import threading
import time
from collections import defaultdict, deque
from functools import wraps

import jwt
from flask import jsonify, render_template, request

# limite para 429
RATE_LIMIT_MAX = 60
RATE_LIMIT_GLOBAL_MAX = 300
RATE_LIMIT_WINDOW = 60

_rate_limit_store = defaultdict(deque)
_rate_limit_global = deque()
_rate_limit_lock = threading.Lock()


# usuario e senha para adm da api
JWT_SECRET = os.environ["JWT_SECRET"]
API_USER = os.environ["API_USER"]
API_PASS = os.environ["API_PASS"]

# usuario de demonstracao para portfolio
DEMO_USER = "user"
DEMO_PASS = "user"

# limites definidos para o usuarios de demonstracao
DEMO_POST_LIMIT_MAX = 10
DEMO_POST_LIMIT_WINDOW = 3600
_demo_post_store = defaultdict(deque)

# limite de requisições de login falhas para evitar brute-force
LOGIN_FAIL_MAX = 5
LOGIN_FAIL_WINDOW = 900
_login_fail_store = defaultdict(deque)

# criar produtos, com apenas dois atributos permitidos, cujo banco ja mantem cadastrado.
# caso mais algum atributo seja necessario, como estampa, por exemplo, precisa adicionar no banco tambem
ATRIBUTOS_PERMITIDOS = {
    "tamanho": "tam",
    "cor": "cor",
}

# customer serviços meo
# regex para pegar o email e o telefone brasileiro com DDI 55, que é o padrão do sistema
EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
TELEFONE_BR_REGEX = re.compile(r"^55[1-9][0-9]{9,10}$")


# funcao para pegar o IP do cliente por proxy reverso --
def _get_client_ip():
    forwarded_for = request.headers.get("X-Forwarded-For", "")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()[:45]
    return (request.remote_addr or "unknown")[:45]


# funcao para ler o token jwt e decodificalo
def _get_jwt_payload():
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        token = auth.split(" ", 1)[1].strip()
        try:
            return jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        except Exception:
            pass
    return None


# funcao para entender se o user logado e adm ou demo, ou se e do proprio sistema
def _get_current_user():
    payload = _get_jwt_payload()
    if payload:
        return str(payload.get("sub") or "api")
    return "sistema"


# funcao auxiliar para saber se o token atual e do usuario demo
def _is_demo():
    payload = _get_jwt_payload() or {}
    return payload.get("role") == "demo"


# funcao para verificar se o sku ja existe em algum produto ou variacao, ele retorna a mensagem do erro certinho para aparecer para o usuario
def _verificar_sku_global_livre(cur, sku, ignorar_id_produto=None, ignorar_id_variacao=None):
    if ignorar_id_produto is not None:
        cur.execute(
            "SELECT 1 FROM PRODUTO WHERE UPPER(sku) = :sku AND id_produto != :id_prod",
            {"sku": sku, "id_prod": ignorar_id_produto},
        )
    else:
        cur.execute("SELECT 1 FROM PRODUTO WHERE UPPER(sku) = :sku", {"sku": sku})
    if cur.fetchone():
        return f"Conflito de SKU: já existe um produto pai usando o SKU '{sku}'."

    if ignorar_id_variacao is not None:
        cur.execute(
            "SELECT 1 FROM VARIACAO WHERE UPPER(sku_variacao) = :sku AND id_variacao != :id_var",
            {"sku": sku, "id_var": ignorar_id_variacao},
        )
    else:
        cur.execute("SELECT 1 FROM VARIACAO WHERE UPPER(sku_variacao) = :sku", {"sku": sku})
    if cur.fetchone():
        return f"Conflito de SKU: já existe uma variação usando o SKU '{sku}'."

    return None


# funcao para verificar se o email, cpf/cnpj ou telefone ja existe em outro cliente
def _verificar_cliente_duplicado(cur, email=None, cpf_cnpj=None, telefone=None, ignorar_id_cliente=None):
    filtro_id = " AND id_cliente != :id_cli" if ignorar_id_cliente is not None else ""

    if email is not None:
        params = {"val": email}
        if ignorar_id_cliente is not None:
            params["id_cli"] = ignorar_id_cliente
        cur.execute(f"SELECT 1 FROM CLIENTE WHERE LOWER(email) = :val{filtro_id}", params)
        if cur.fetchone():
            return f"Já existe um cliente cadastrado com o e-mail '{email}'."

    if cpf_cnpj is not None:
        params = {"val": cpf_cnpj}
        if ignorar_id_cliente is not None:
            params["id_cli"] = ignorar_id_cliente
        cur.execute(f"SELECT 1 FROM CLIENTE WHERE cpf_cnpj = :val{filtro_id}", params)
        if cur.fetchone():
            return "Já existe um cliente cadastrado com este CPF/CNPJ."

    if telefone is not None:
        params = {"val": telefone}
        if ignorar_id_cliente is not None:
            params["id_cli"] = ignorar_id_cliente
        cur.execute(f"SELECT 1 FROM CLIENTE WHERE telefone = :val{filtro_id}", params)
        if cur.fetchone():
            return f"Já existe um cliente cadastrado com o telefone '{telefone}'."

    return None


# função de "antes de qualquer requisição" para aplicar o rate limit e restrições do usuário demo
def aplicar_rate_limit():
    # Não limita a tela de documentação (/), /dashboard nem health-check
    if not request.path.startswith("/api/") or request.path == "/api/health":
        return None

    ip = _get_client_ip()
    agora = time.monotonic()

    with _rate_limit_lock:
        # 1. Limpa e checa o limite global
        while _rate_limit_global and (agora - _rate_limit_global[0]) >= RATE_LIMIT_WINDOW:
            _rate_limit_global.popleft()

        if len(_rate_limit_global) >= RATE_LIMIT_GLOBAL_MAX:
            retry_after = max(1, int(RATE_LIMIT_WINDOW - (agora - _rate_limit_global[0])))
            resp = jsonify({
                "erro": f"Limite global da API excedido ({RATE_LIMIT_GLOBAL_MAX}/min). Tente novamente em {retry_after}s."
            })
            resp.status_code = 429
            resp.headers["Retry-After"] = str(retry_after)
            resp.headers["X-RateLimit-Scope"] = "global"
            return resp

        # 2. Limpa e checa o limite por IP
        janela = _rate_limit_store[ip]
        while janela and (agora - janela[0]) >= RATE_LIMIT_WINDOW:
            janela.popleft()

        if len(janela) >= RATE_LIMIT_MAX:
            retry_after = max(1, int(RATE_LIMIT_WINDOW - (agora - janela[0])))
            resp = jsonify({
                "erro": f"Limite de requisições excedido ({RATE_LIMIT_MAX}/min por IP). Tente novamente em {retry_after}s."
            })
            resp.status_code = 429
            resp.headers["Retry-After"] = str(retry_after)
            resp.headers["X-RateLimit-Limit"] = str(RATE_LIMIT_MAX)
            resp.headers["X-RateLimit-Remaining"] = "0"
            resp.headers["X-RateLimit-Scope"] = "ip"
            return resp

        _rate_limit_global.append(agora)
        janela.append(agora)

        # 3. Restrições do usuário de teste (demo)
        if request.path != "/api/login":
            payload = _get_jwt_payload()
            if payload and payload.get("role") == "demo":
                # Bloqueia qualquer DELETE e PUT
                if request.method == "DELETE":
                    return jsonify({
                        "erro": "Usuário de teste (demo) não tem permissão para excluir registros."
                    }), 403

                if request.method == "PUT":
                    return jsonify({
                        "erro": "Usuário de teste (demo) não tem permissão para atualizar registros."
                    }), 403

                # Limita POST a 10 por hora por IP
                if request.method == "POST":
                    janela_demo = _demo_post_store[ip]
                    while janela_demo and (agora - janela_demo[0]) >= DEMO_POST_LIMIT_WINDOW:
                        janela_demo.popleft()

                    if len(janela_demo) >= DEMO_POST_LIMIT_MAX:
                        retry_after = max(1, int(DEMO_POST_LIMIT_WINDOW - (agora - janela_demo[0])))
                        resp = jsonify({
                            "erro": f"Limite do usuário demo atingido ({DEMO_POST_LIMIT_MAX} POSTs/hora por IP). Tente novamente em {retry_after}s."
                        })
                        resp.status_code = 429
                        resp.headers["Retry-After"] = str(retry_after)
                        resp.headers["X-RateLimit-Scope"] = "demo-post-hourly"
                        return resp

                    janela_demo.append(agora)


# função helper para registrar movimentações de estoque no banco, essa eu fiz pelo backend apenas e não pelo banco
# porque a maioria das validações do backend eu faço no bacno também, mas nesse caso só pelo backend para enviar dados
# de quem fez a alteração, como o IP, sem precisar de triggers e procedures muito complexas no banco

#atualização: como passei a utilizar a procedure do banco mais para frente em qualquer movimentação de estoque, essa função virou código morto, mas quero manter para mostrar a evolução do códiogo
def _registrar_mov_estoque(cur, id_variacao, sku_variacao, est_ant, est_novo, tipo, motivo=None):
    cur.execute(
        """INSERT INTO MOVIMENTACAO_ESTOQUE (
               id_variacao, sku_variacao, estoque_anterior, estoque_novo,
               diferenca, tipo, usuario, ip_origem, motivo
           ) VALUES (
               :id_var, :sku_var, :est_ant, :est_novo,
               :dif, :tipo, :usuario, :ip, :motivo
           )""",
        {
            "id_var": id_variacao,
            "sku_var": sku_variacao,
            "est_ant": est_ant,
            "est_novo": est_novo,
            "dif": est_novo - est_ant,
            "tipo": tipo,
            "usuario": _get_current_user(),
            "ip": _get_client_ip(),
            "motivo": motivo,
        },
    )


# bloqueador de rota sem token válido
def require_token(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return jsonify({"erro": "Token ausente. Use: Authorization: Bearer <token>"}), 401

        token = auth.split(" ", 1)[1].strip()
        try:
            jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        except jwt.ExpiredSignatureError:
            return jsonify({"erro": "Token expirado. Faça login novamente."}), 401
        except jwt.InvalidTokenError:
            return jsonify({"erro": "Token inválido."}), 401

        return f(*args, **kwargs)
    return decorated


# organizacao do catalogo em um json agrupando produtos e variacoes
def _agrupar_catalogo(rows):
    produtos = {}

    for row in rows:
        id_prod = row["id_produto"]
        id_var = row["id_variacao"]

        if id_prod not in produtos:
            produtos[id_prod] = {
                "id_produto": id_prod,
                "nome_produto": row["nome_produto"],
                "preco": row["preco"],
                "sku": row["sku"],
                "tem_variacoes": [],
                "_variacoes_map": {},
            }

        prod = produtos[id_prod]

        if id_var not in prod["_variacoes_map"]:
            prod["_variacoes_map"][id_var] = {
                "id_variacao": id_var,
                "sku_variacao": row["sku_variacao"],
                "atributos": {},
                "estoque": row["estoque"],
            }

        if row["attr_nome"] is not None:
            chave = row["attr_nome"].lower()
            prod["_variacoes_map"][id_var]["atributos"][chave] = row["attr_valor"]

            if chave not in prod["tem_variacoes"]:
                prod["tem_variacoes"].append(chave)

    resultado = []
    for prod in produtos.values():
        prod["variacoes"] = list(prod.pop("_variacoes_map").values())
        resultado.append(prod)

    return resultado


# funcao para validacao do payload, se tem os atributos necessários e obrigatorios e os carai tudo, tipo
# se nao tiver variações nao é necessário mandar tem_variacoes nem variacoes, 
# mas se mandar variacoes precisa mandar tem_variacoes e todo o resto e vice-versa
def _validar_payload_produto(body):
    # "se nao vier nada ou vier um json vazio"
    if not isinstance(body, dict) or not body:
        return None, ("JSON inválido ou vazio. Envie um objeto JSON.", 400)

    nome = str(body.get("nome_produto") or "").strip()
    sku = str(body.get("sku") or "").strip().upper()
    preco = body.get("preco")

    # "se informacoes obrigatorias nao vierem"
    if not nome or not sku or preco is None:
        return None, ("Campos obrigatórios: nome_produto, sku, preco.", 400)

    if "/" in sku:
        return None, ("O campo 'sku' não pode conter o caractere '/'.", 400)

    try:
        if isinstance(preco, bool):
            raise ValueError()
        preco = float(preco)
        if not math.isfinite(preco) or preco < 0:
            raise ValueError()
    except (TypeError, ValueError):
        return None, ("O campo 'preco' deve ser um número positivo.", 400)

    tem_variacoes = body.get("tem_variacoes")
    variacoes = body.get("variacoes")

    if tem_variacoes is None and variacoes is None:
        return {
            "nome": nome,
            "sku": sku,
            "preco": preco,
            "tem_variacoes": None,
            "variacoes": None,
        }, None

    if not isinstance(tem_variacoes, list) or not tem_variacoes:
        return None, ("Ao enviar 'variacoes', informe também 'tem_variacoes' (ex: ['tamanho', 'cor']).", 400)

    tem_variacoes_norm = [str(a).strip().lower() for a in tem_variacoes]
    for attr in tem_variacoes_norm:
        if attr not in ATRIBUTOS_PERMITIDOS:
            return None, (
                f"Atributo inválido em 'tem_variacoes': '{attr}'. Permitidos: {list(ATRIBUTOS_PERMITIDOS.keys())}.",
                400,
            )

    if not isinstance(variacoes, list) or not variacoes:
        return None, ("Informe ao menos uma variação em 'variacoes'.", 400)

    skus_var_payload = set()
    variacoes_limpas = []
    for i, var in enumerate(variacoes, start=1):
        if not isinstance(var, dict):
            return None, (f"Variação #{i} inválida: esperado um objeto JSON.", 400)

        sku_var = str(var.get("sku_variacao") or "").strip().upper()
        atributos = var.get("atributos")

        if not sku_var:
            return None, (f"Variação #{i}: 'sku_variacao' é obrigatório.", 400)
        if "/" in sku_var:
            return None, (f"Variação #{i}: 'sku_variacao' não pode conter o caractere '/'.", 400)
        if sku_var == sku:
            return None, (
                f"Variação #{i}: 'sku_variacao' ('{sku_var}') não pode ser igual ao SKU do produto pai.",
                400,
            )
        if sku_var in skus_var_payload:
            return None, (f"Variação #{i}: 'sku_variacao' duplicado no payload: '{sku_var}'.", 400)
        skus_var_payload.add(sku_var)

        if not isinstance(atributos, dict) or not atributos:
            return None, (f"Variação '{sku_var}': 'atributos' deve ser um objeto não vazio.", 400)

        atributos_norm = {str(k).strip().lower(): str(v).strip() for k, v in atributos.items()}
        for k, v in atributos_norm.items():
            if k not in tem_variacoes_norm:
                return None, (
                    f"Variação '{sku_var}': atributo '{k}' não está em 'tem_variacoes' ({tem_variacoes_norm}).",
                    400,
                )
            if not v:
                return None, (f"Variação '{sku_var}': valor do atributo '{k}' não pode ser vazio.", 400)

        for k in tem_variacoes_norm:
            if k not in atributos_norm:
                return None, (
                    f"Variação '{sku_var}': falta o atributo obrigatório '{k}' definido em 'tem_variacoes'.",
                    400,
                )

        variacoes_limpas.append({
            "sku_variacao": sku_var,
            "atributos": atributos_norm,
        })

    return {
        "nome": nome,
        "sku": sku,
        "preco": preco,
        "tem_variacoes": tem_variacoes_norm,
        "variacoes": variacoes_limpas,
    }, None


# funcao para validar se os atributos enviados no payload existem no banco e pegar seus IDs para inserir nas tabelas de relacionamento
def _buscar_ids_atributos(cur, tem_variacoes_norm):
    map_attr_id = {}
    for nome_attr in tem_variacoes_norm:
        codigo = ATRIBUTOS_PERMITIDOS[nome_attr]
        cur.execute("SELECT id_atributo FROM ATRIBUTO WHERE codigo = :codigo", {"codigo": codigo})
        row = cur.fetchone()
        if not row:
            raise LookupError(f"Atributo '{codigo}' não encontrado no banco.")
        map_attr_id[nome_attr] = row[0]
    return map_attr_id


# funcao para limpar os dígitos de CPF/CNPJ e telefone, removendo qualquer caractere não numérico, exemplo: +55 (47) 99999-9999 vira 5547999999999
def _limpar_digitos(valor):
    return re.sub(r"\D", "", str(valor or ""))


# funcao para validar CPF e CNPJ, impedindo do cliente enviar CPF/CNPJ inválido.
# A validação é feita com base no algoritmo oficial de cálculo dos dígitos verificadores da receita federal
def _validar_cpf(cpf):
    if len(cpf) != 11 or cpf == cpf[0] * 11:
        return False
    for tamanho in (9, 10):
        soma = sum(int(cpf[i]) * (tamanho + 1 - i) for i in range(tamanho))
        digito = (soma * 10 % 11) % 10
        if digito != int(cpf[tamanho]):
            return False
    return True


# funcao para validar CNPJ, impedindo do cliente enviar CNPJ inválido de acordo com o algoritmo oficial de cálculo dos dígitos verificadores da receita federal tamben
def _validar_cnpj(cnpj):
    if len(cnpj) != 14 or cnpj == cnpj[0] * 14:
        return False
    pesos_lista = (
        [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2],
        [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2],
    )
    for pesos in pesos_lista:
        soma = sum(int(cnpj[i]) * pesos[i] for i in range(len(pesos)))
        resto = soma % 11
        digito = 0 if resto < 2 else 11 - resto
        if digito != int(cnpj[len(pesos)]):
            return False
    return True


# função auxiliar para devolver JSON nas rotas /api/ e página HTML nas rotas de navegador
def _tratar_erro_http(status_code, titulo, mensagem):
    if request.path.startswith("/api/"):
        return jsonify({
            "erro": mensagem,
            "status": status_code,
            "rota": request.path,
        }), status_code

    return render_template(
        "erro.html",
        status_code=status_code,
        titulo=titulo,
        mensagem=mensagem,
    ), status_code