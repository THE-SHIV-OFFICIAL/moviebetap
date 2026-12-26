import logging
from aiohttp import web
from .route import routes
from .api_routes import api_routes, cors_middleware
from .admin_panel import admin_routes

logger = logging.getLogger(__name__)


async def web_server():
    web_app = web.Application(client_max_size=30000000, middlewares=[cors_middleware])
    web_app.add_routes(api_routes)    # /api/v1/* and /site BEFORE catch-all stream routes
    web_app.add_routes(admin_routes)  # /admin panel
    web_app.add_routes(routes)        # /health, /w/{id}, /watch/{id}, /{id}
    return web_app
