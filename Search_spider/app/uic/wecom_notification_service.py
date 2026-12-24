from __future__ import annotations

from dataclasses import dataclass

import asyncio
import logging
import os
from typing import Any
from datetime import datetime, timezone

import aiohttp


from .module_owners import DEFAULT_MODULE_OWNER_USERNAMES

MODULE_MENTION_USER_IDS = {code:[username] for code,username in DEFAULT_MODULE_OWNER_USERNAMES.items()}


@dataclass(frozen=True)
class PreparedModuleDispatchNotification:
    """Detached values; safe after the preparing repository has closed."""
    content: str
    task_id: str
    module_code: str
    mention_user_ids: tuple[str, ...]


class WeComNotificationService:
    def __init__(self, repository: Any) -> None:
        self.repository = repository
        self.webhook_url = str(os.getenv("UIC_WECOM_WEBHOOK_URL") or "").strip()
        self.default_mention_user_ids = self._parse_mention_user_ids(
            os.getenv("UIC_WECOM_MENTION_USER_ID") or "liuguiqi"
        )
        self.use_module_mentions = self._env_enabled("UIC_WECOM_USE_MODULE_MENTION_IDS")
        self.logger = logging.getLogger("uic.wecom")
        self._tasks: set[asyncio.Task[Any]] = set()

    def schedule_precreated_task(
        self,
        institution_name: str,
        module_code: str,
        primary_owner_user_id: Any | None = None,
    ) -> None:
        if not self.webhook_url:
            self.logger.warning(
                "企微通知未配置，跳过预创任务通知 institution=%s module=%s",
                institution_name, module_code,
            )
            return
        module = self.repository.fetch_one(
            "SELECT display_name FROM uic_service_modules WHERE module_code=?",
            (str(module_code),),
        )
        module_name = str((module or {}).get("display_name") or module_code)
        mention_user_ids = self._precreated_task_mention_user_ids(
            str(module_code), primary_owner_user_id
        )
        mentions = "\n".join(f"<@{user_id}>" for user_id in mention_user_ids)
        content = (
            f"{mentions}\n"
            f"ReconFlow 已为“{institution_name}”首次启用“{module_name}”模块，并预创了定时任务。"
        )
        task = asyncio.create_task(
            self._send_with_retry(content, institution_name, module_name, mention_user_ids),
            name="uic-wecom-precreated-task",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def schedule_module_dispatch_result(
        self,
        *,
        module_code: str,
        task_id: str,
        dispatch_result: dict[str, Any],
        task_type: str = "realtime",
        schedule_frequency_label: str | None = None,
    ) -> None:
        prepared = self.prepare_module_dispatch_result(
            module_code=module_code, task_id=task_id, dispatch_result=dispatch_result,
            task_type=task_type, schedule_frequency_label=schedule_frequency_label,
        )
        if prepared is not None:
            self.schedule_prepared_module_dispatch_result(prepared)

    def prepare_module_dispatch_result(
        self,
        *,
        module_code: str,
        task_id: str,
        dispatch_result: dict[str, Any],
        task_type: str = "realtime",
        schedule_frequency_label: str | None = None,
    ) -> PreparedModuleDispatchNotification | None:
        if not self.webhook_url:
            self.logger.warning(
                "企微通知未配置，跳过模块下发通知 module=%s task_id=%s",
                module_code, task_id,
            )
            return
        content, mention_user_ids = self.build_module_dispatch_message(
            module_code=module_code,
            task_id=task_id,
            http_status=dispatch_result.get("status"),
            accepted=bool(dispatch_result.get("accepted")),
            error_code=dispatch_result.get("error_code"),
            response_message=dispatch_result.get("response_message"),
            reason=dispatch_result.get("reason"),
            task_type=task_type,
            schedule_frequency_label=schedule_frequency_label,
        )
        return PreparedModuleDispatchNotification(
            content=str(content), task_id=str(task_id), module_code=str(module_code),
            mention_user_ids=tuple(str(value) for value in mention_user_ids),
        )

    def schedule_prepared_module_dispatch_result(self, prepared: PreparedModuleDispatchNotification) -> None:
        """Admit on the application's loop; no message/recipient database lookup."""
        task = asyncio.create_task(
            self._send_with_retry(prepared.content, prepared.task_id, prepared.module_code,
                                  list(prepared.mention_user_ids)),
            name="uic-wecom-module-dispatch",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def build_module_dispatch_message(
        self,
        *,
        module_code: str,
        task_id: str,
        http_status: Any,
        accepted: bool,
        error_code: Any,
        response_message: Any,
        reason: Any,
        task_type: str = "realtime",
        schedule_frequency_label: str | None = None,
    ) -> tuple[str, list[str]]:
        mention_user_ids = ["liuguiqi"] if str(task_type or "").strip().lower() == "scheduled" else self._module_owner_user_ids(str(module_code))
        mentions = "\n".join(f"<@{user_id}>" for user_id in mention_user_ids)
        interface_label = "审核接口"
        result_label = "ReconFlow审核下发"
        status_line = f"{interface_label}：HTTP {http_status}" if http_status not in (None, "") else f"{interface_label}：未返回 HTTP 状态"
        task_type_line = self._task_type_line(task_type, schedule_frequency_label)
        lines = [
            mentions,
            "",
            f"【{result_label}成功】" if accepted else f"【{result_label}失败】",
            task_type_line,
            f"任务id：{task_id}",
            status_line,
        ]
        if not accepted:
            lines.append(f"失败原因：{self._module_dispatch_failure_reason(error_code, response_message, reason)}")
        return "\n".join(lines), mention_user_ids

    def schedule_scheduled_delivery_result(
        self,
        *,
        module_code: str,
        institution_name: str,
        schedule_id: str,
        task_id: str,
        view_id: str,
        submitted_at: str,
        accepted: bool,
        failure_reason: str | None = None,
        failure_stage: str | None = None,
    ) -> None:
        if not self.webhook_url:
            self.logger.warning("企微通知未配置，跳过定时投递通知 schedule_id=%s", schedule_id)
            return
        content, mention_user_ids = self.build_scheduled_delivery_message(
            module_code=module_code,
            institution_name=institution_name,
            schedule_id=schedule_id,
            task_id=task_id,
            view_id=view_id,
            submitted_at=submitted_at,
            accepted=accepted,
            failure_reason=failure_reason,
            failure_stage=failure_stage,
        )
        task = asyncio.create_task(
            self._send_with_retry(content, institution_name, module_code, mention_user_ids),
            name="uic-wecom-scheduled-delivery",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def build_scheduled_delivery_message(
        self,
        *,
        module_code: str,
        institution_name: str,
        schedule_id: str,
        task_id: str,
        view_id: str,
        submitted_at: str,
        accepted: bool,
        failure_reason: str | None = None,
        failure_stage: str | None = None,
    ) -> tuple[str, list[str]]:
        mention_user_ids = ["liuguiqi"]
        module = self.repository.fetch_one(
            "SELECT display_name FROM uic_service_modules WHERE module_code=?",
            (str(module_code),),
        )
        module_name = str((module or {}).get("display_name") or module_code)
        if accepted:
            title = "【ReconFlow定时任务提交成功】"
        elif failure_stage == "realtime_create":
            title = "【ReconFlow定时任务创建失败】"
        else:
            title = "【ReconFlow模块投递失败】"
        lines = [
            "<@liuguiqi>",
            "",
            title,
            f"机构：{institution_name}",
            f"所属模块：{module_name}",
            f"定时任务：{schedule_id}",
            f"采集任务 ID：{task_id}",
            f"采集视图 ID：{view_id}",
            f"提交时间：{submitted_at}",
        ]
        if not accepted:
            lines.append(f"失败原因：{str(failure_reason or '投递失败')[:500]}")
        return "\n".join(lines), mention_user_ids


    @staticmethod
    def _task_type_line(task_type: Any, schedule_frequency_label: Any = None) -> str:
        if str(task_type or "").strip().lower() == "scheduled":
            label = str(schedule_frequency_label or "").strip()
            return f"任务类型：定时任务（{label}）" if label else "任务类型：定时任务"
        return "任务类型：实时任务"

    def _precreated_task_mention_user_ids(
        self, module_code: str, primary_owner_user_id: Any | None = None
    ) -> list[str]:
        owner_mention = self._primary_owner_mention_user_id(primary_owner_user_id)
        if owner_mention:
            return [owner_mention]
        return self._mention_user_ids_for_module(module_code)

    def _mention_user_ids_for_module(self, module_code: str) -> list[str]:
        configured = MODULE_MENTION_USER_IDS.get(str(module_code), [])
        if configured:
            return configured
        return self.default_mention_user_ids or ["liuguiqi"]

    def _primary_owner_mention_user_id(self, primary_owner_user_id: Any | None) -> str | None:
        if primary_owner_user_id in (None, ""):
            return None
        try:
            owner_id = int(primary_owner_user_id)
        except (TypeError, ValueError):
            return None
        owner = self.repository.fetch_one(
            "SELECT username,display_name FROM uic_users WHERE user_id=? AND enabled=1",
            (owner_id,),
        )
        if owner is None:
            return None
        username = str(owner.get("username") or "").strip()
        display_name = str(owner.get("display_name") or "").strip()
        return username or display_name or None

    @staticmethod
    def _module_owner_user_ids(module_code: str) -> list[str]:
        configured = MODULE_MENTION_USER_IDS.get(str(module_code), [])
        return configured or ["liuguiqi"]

    @staticmethod
    def _module_dispatch_failure_reason(error_code: Any, response_message: Any, reason: Any) -> str:
        if str(error_code or "").strip().upper() == "INVALID_RESPONSE":
            return "审核 API 返回非 JSON 响应"
        clean_message = str(response_message or "").strip()
        if clean_message:
            return clean_message
        reason_map = {
            "timeout": "审核 API 请求超时",
            "unavailable": "审核 API 暂不可用",
            "http_error": "审核 API 返回失败状态",
            "api_rejected": "审核 API 拒绝接收",
            "invalid_response": "审核 API 返回异常响应",
        }
        return reason_map.get(str(reason or "").strip(), "审核 API 下发失败")

    @staticmethod
    def _parse_mention_user_ids(raw: str) -> list[str]:
        user_ids = [item.strip() for item in str(raw or "").replace(";", ",").split(",")]
        return [item for item in user_ids if item]

    @staticmethod
    def _env_enabled(name: str) -> bool:
        return str(os.getenv(name) or "").strip().lower() in {"1", "true", "yes", "on"}

    async def send_scheduled_batch(self, snapshot: dict[str, Any], phase: str, batch_key: str) -> bool:
        from .scheduled_wecom_batch import build_batch_message
        if not self.webhook_url:
            self.logger.warning("scheduled_batch_webhook_not_configured batch=%s phase=%s",batch_key,phase)
            return False
        return await self._send_with_retry(
            lambda sent_at: build_batch_message(snapshot,phase,sent_at),
            batch_key,"scheduled_batch:"+phase,["liuguiqi"])

    async def _send_with_retry(
        self, content: Any, institution_name: str, module_name: str, mention_user_ids: list[str]
    ) -> bool:
        payload = {
            "msgtype": "markdown",
            "markdown": {
                "content": content,
                "mentioned_list": mention_user_ids,
            },
        }
        for attempt in range(1, 4):
            try:
                if callable(content):
                    sent_at = datetime.now(timezone.utc)
                    payload["markdown"]["content"] = content(sent_at)
                    self.logger.info("scheduled_batch_send_attempt batch=%s phase=%s attempt=%s notified_at=%s",
                                     institution_name,module_name,attempt,sent_at.isoformat())
                timeout = aiohttp.ClientTimeout(total=15)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.post(self.webhook_url, json=payload) as response:
                        body = await response.json(content_type=None)
                        if response.status == 200 and int(body.get("errcode", -1)) == 0:
                            self.logger.info(
                                "企微通知发送成功 institution=%s module=%s attempt=%d",
                                institution_name, module_name, attempt,
                            )
                            if callable(content):
                                self.logger.info("scheduled_batch_send_ack batch=%s phase=%s attempt=%s accepted_at=%s",
                                                 institution_name,module_name,attempt,datetime.now(timezone.utc).isoformat())
                            return True
                        reason = (
                            f"http_status={response.status},"
                            f"errcode={body.get('errcode')},"
                            f"errmsg={body.get('errmsg')}"
                        )
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
            self.logger.warning(
                "企微通知发送失败 institution=%s module=%s attempt=%d/3 reason=%s",
                institution_name, module_name, attempt, reason,
            )
            if attempt < 3:
                await asyncio.sleep(attempt)
        self.logger.error(
            "企微通知最终失败 institution=%s module=%s",
            institution_name, module_name,
        )
        return False
