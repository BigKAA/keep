import asyncio
import contextlib
import datetime
import logging
import uuid
from filelock import FileLock, Timeout
import redis
from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl
from keep.api.bl.maintenance_windows_bl import MaintenanceWindowsBl
from keep.api.bl.dismissal_expiry_bl import DismissalExpiryBl
from keep.api.consts import REDIS, WATCHER_LAPSED_TIME

logger = logging.getLogger(__name__)

WATCHER_LOCK_TTL = WATCHER_LAPSED_TIME + 10
WATCHER_RENEW_INTERVAL = max(1, WATCHER_LOCK_TTL // 3)
RENEW_WATCHER_LOCK = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("expire", KEYS[1], ARGV[2])
end
return 0
"""
DELETE_WATCHER_LOCK = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
end
return 0
"""


async def _renew_watcher_lock(redis_instance, lock_key, owner_token):
    while True:
        await asyncio.sleep(WATCHER_RENEW_INTERVAL)
        try:
            renewed = await redis_instance.eval(
                RENEW_WATCHER_LOCK,
                1,
                lock_key,
                owner_token,
                WATCHER_LOCK_TTL,
            )
            if not renewed:
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Failed to renew watcher lock")


async def _delete_watcher_lock(redis_instance, lock_key, owner_token):
    try:
        await redis_instance.eval(
            DELETE_WATCHER_LOCK,
            1,
            lock_key,
            owner_token,
            WATCHER_LOCK_TTL,
        )
    except Exception:
        logger.exception("Failed to release watcher lock")


async def async_process_watcher(*args):
    if REDIS:
        ctx = args[0]
        redis_instance: redis.Redis = ctx.get("redis")
        lock_key = "lock:watcher:process"
        owner_token = uuid.uuid4().hex
        is_exec_stopped = await redis_instance.set(
            lock_key, owner_token, ex=WATCHER_LOCK_TTL, nx=True
        )
        if not is_exec_stopped:
            logger.info("Watcher process is already running, skipping this run.")
            return
        logger.info("Watcher process started, acquiring lock.")
        renewal_task = asyncio.create_task(
            _renew_watcher_lock(redis_instance, lock_key, owner_token)
        )
        try:
            loop = asyncio.get_running_loop()
            
            # Run maintenance windows recovery
            resp = await loop.run_in_executor(ctx.get("pool"), MaintenanceWindowsBl.recover_strategy, logger)
            
            # Run dismissal expiry check
            await loop.run_in_executor(
                ctx.get("pool"),
                DismissalExpiryBl.check_dismissal_expiry,
                logger
            )

            await loop.run_in_executor(
                ctx.get("pool"),
                AlertmanagerSilencesBl.run_reconciliation,
                logger,
            )
            
        except Exception as e:
            logger.error("Error in watcher process: %s", e, exc_info=True)
            raise
        finally:
            renewal_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await renewal_task
            await _delete_watcher_lock(redis_instance, lock_key, owner_token)
            logger.info("Watcher process completed and lock released.")
        return resp
    else:
        while True:
            init_time = datetime.datetime.now()
            try:
                with FileLock("/tmp/watcher_process.lock", timeout=WATCHER_LAPSED_TIME//2):
                    logger.info("Watcher process started, acquiring lock.")
                    loop = asyncio.get_running_loop()
                    
                    # Run maintenance windows recovery
                    resp = await loop.run_in_executor(None, MaintenanceWindowsBl.recover_strategy, logger)
                    
                    # Run dismissal expiry check
                    await loop.run_in_executor(
                        None,
                        DismissalExpiryBl.check_dismissal_expiry,
                        logger
                    )

                    await loop.run_in_executor(
                        None,
                        AlertmanagerSilencesBl.run_reconciliation,
                        logger,
                    )
                    
                    logger.info(f"Sleeping for {WATCHER_LAPSED_TIME} seconds before next run.")
                    complete_time = datetime.datetime.now()
                    await asyncio.sleep(max(0, WATCHER_LAPSED_TIME - (complete_time - init_time).total_seconds()))
                    logger.info("Watcher process completed.")
            except Timeout:
                logger.info("Watcher process is already running, skipping this run.")