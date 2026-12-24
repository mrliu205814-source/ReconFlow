"""Private message preparation and synchronous, detached app-loop admission.

The worker waits only for admission, never for the notification send. The
application retains its tracked tasks and existing close/drain semantics.
The owning loop must stay alive until admitted scheduler work has drained.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import Future
from contextvars import copy_context
import logging


class DetachedModuleDispatchNotifications:
    def __init__(self, private_preparer, owning_loop, admission):
        self.private_preparer = private_preparer
        self.owning_loop = owning_loop
        self.admission = admission

    def schedule_module_dispatch_result(self, **kwargs):
        prepared = self.private_preparer.prepare_module_dispatch_result(**kwargs)
        if prepared is None:
            return
        # The queued closure captures detached values and the app admission
        # only, never self/private_preparer or its repository.
        admission = self.admission
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if current is self.owning_loop:
            admission(prepared)
            return
        result = Future()
        def admit():
            try:
                admission(prepared)
            except BaseException as exc:
                result.set_exception(exc)
            else:
                result.set_result(None)
        try:
            self.owning_loop.call_soon_threadsafe(admit, context=copy_context())
            result.result()
        except BaseException:
            # Legacy dispatch swallows notification errors. Do not conceal an
            # invalid admission/loop boundary behind that compatibility rule.
            logging.getLogger(__name__).exception('scheduler_notification_admission_failed')
            raise
