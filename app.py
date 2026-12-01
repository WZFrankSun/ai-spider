import uvicorn

from app.monitoring.bootstrap import create_application
from app.monitoring.runtime_config import load_monitoring_config


config = load_monitoring_config()
app = create_application(config)


if __name__ == "__main__":
    # 批次重启恢复依赖单服务进程，避免误结束其他 worker 的活动批次。
    uvicorn.run(app, host=config.host, port=config.port, reload=False, workers=1)
