import logging
import os
from contextlib import asynccontextmanager

import uvicorn

from app.monitoring.bootstrap import create_application
from app.monitoring.entrypoints.logging_setup import configure_service_logging, log_event
from app.monitoring.runtime_config import MonitoringRuntimeConfig, load_monitoring_config


logger = logging.getLogger("app.service")


def build_service():
    stage = "configuration"
    try:
        config = load_monitoring_config()
        configure_service_logging(config.log_dir, config.log_level)
        log_event(logger, logging.INFO, "service_starting", pid=os.getpid(), mode=config.mode)
        stage = "application"
        application = create_application(config)
    except Exception:
        if stage == "configuration":
            defaults = MonitoringRuntimeConfig()
            configure_service_logging(defaults.log_dir, defaults.log_level)
        log_event(logger, logging.ERROR, "service_startup_failed", stage=stage, exc_info=True)
        raise SystemExit(1) from None

    original_lifespan = application.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app):
        ready = False
        try:
            async with original_lifespan(app):
                ready = True
                log_event(logger, logging.INFO, "service_ready", pid=os.getpid(), mode=config.mode)
                yield
        except Exception:
            event = "service_shutdown_failed" if ready else "service_startup_failed"
            log_event(logger, logging.ERROR, event, stage="lifespan", exc_info=True)
            raise
        finally:
            if ready:
                log_event(logger, logging.INFO, "service_stopped", pid=os.getpid())

    application.router.lifespan_context = lifespan
    return config, application


config, app = build_service()


if __name__ == "__main__":
    # 批次重启恢复依赖单服务进程，避免误结束其他 worker 的活动批次。
    try:
        uvicorn.run(app, host=config.host, port=config.port, reload=False, workers=1,
                    log_config=None, access_log=False, proxy_headers=not config.workbuddy_enabled)
    except SystemExit as error:
        if error.code:
            log_event(logger, logging.ERROR, "service_exit_failed", stage="server")
        raise
    except Exception:
        log_event(logger, logging.ERROR, "service_exit_failed", stage="server", exc_info=True)
        raise SystemExit(1) from None
