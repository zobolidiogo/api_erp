import os
from dotenv import load_dotenv
from flask import Flask, request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# carrega o .env da raiz antes de importar helpers (que lê os.environ no topo)
load_dotenv(os.path.join(BASE_DIR, ".env"))

from backend.helpers import _tratar_erro_http, aplicar_rate_limit
from backend.routes.api_routes import api_bp
from backend.routes.frontend_routes import frontend_bp


def create_app():
    app = Flask(
        __name__,
        template_folder=os.path.join(BASE_DIR, "templates"),
        static_folder=os.path.join(BASE_DIR, "static"),
    )
    app.json.ensure_ascii = False

    # aplica o rate limit e restrições do usuário demo antes das requisições
    app.before_request(aplicar_rate_limit)

    # registra as rotas separadas (frontend e api)
    app.register_blueprint(frontend_bp)
    app.register_blueprint(api_bp)

    @app.errorhandler(404)
    def erro_404(e):
        return _tratar_erro_http(
            404,
            "Página ou rota não encontrada",
            f"A rota '{request.path}' não existe. Confira os endpoints disponíveis na documentação.",
        )

    @app.errorhandler(405)
    def erro_405(e):
        return _tratar_erro_http(
            405,
            "Método HTTP não permitido",
            f"O método '{request.method}' não é permitido na rota '{request.path}'.",
        )

    @app.errorhandler(500)
    def erro_500(e):
        return _tratar_erro_http(
            500,
            "Erro interno no servidor",
            "Ocorreu um erro interno inesperado ao processar a requisição.",
        )

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True, use_reloader=False, port=5000)