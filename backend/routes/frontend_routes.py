from flask import Blueprint, render_template

frontend_bp = Blueprint("frontend", __name__)


# documentação da API
@frontend_bp.get("/")
def index():
    return render_template("index.html")


# rotas de render template do dashboard. as variáveis de id ou sku são para fazer a requisição correta da página pelo html
@frontend_bp.get("/dashboard")
def dash_home():
    return render_template("dashboard.html", active_page="dashboard")


@frontend_bp.get("/dashboard/pedidos")
def dash_pedidos():
    return render_template("pedidos.html", active_page="pedidos")


@frontend_bp.get("/dashboard/pedidos/<int:id_pedido>")
def dash_pedido_detalhe(id_pedido):
    return render_template("pedido_detalhe.html", active_page="pedidos", id_pedido=id_pedido)


@frontend_bp.get("/dashboard/produtos")
def dash_produtos():
    return render_template("produtos.html", active_page="produtos")


@frontend_bp.get("/dashboard/produtos/<string:sku>")
def dash_produto_detalhe(sku):
    return render_template("produto_detalhe.html", active_page="produtos", sku=sku.strip().upper())


@frontend_bp.get("/dashboard/clientes")
def dash_clientes():
    return render_template("clientes.html", active_page="clientes")


@frontend_bp.get("/dashboard/clientes/<int:id_cliente>")
def dash_cliente_detalhe(id_cliente):
    return render_template("cliente_detalhe.html", active_page="clientes", id_cliente=id_cliente)


@frontend_bp.get("/dashboard/movimentacoes")
def dash_movimentacoes():
    return render_template("movimentacoes.html", active_page="movimentacoes")