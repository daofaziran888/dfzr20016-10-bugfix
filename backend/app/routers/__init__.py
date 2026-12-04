"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from app.routers import backflow, resource

# 元素为路由模块，app.main 通过 module.router 注册 APIRouter。
ROUTERS = [backflow, resource]
