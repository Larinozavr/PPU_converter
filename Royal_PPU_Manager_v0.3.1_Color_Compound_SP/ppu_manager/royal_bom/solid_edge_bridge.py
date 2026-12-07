"""The ONLY module that communicates with Solid Edge.

Do not execute against writable production shares. Use an OS account with
read-only permissions on BOTH Чертеж2 and every externally linked model path.
"""
from __future__ import annotations
import os
from pathlib import Path
import subprocess
import traceback
from datetime import datetime, timezone

from .bom_core import (AssemblyInspector, InspectionError, SafetyError,
                      ensure_safe_paths, prepare_copy, sha256_of, write_json_atomic)


def edge_running():
    """Fail closed: existing session would make COM ownership ambiguous."""
    if os.name != "nt":
        raise InspectionError("Для Solid Edge API необходим Windows")
    try:
        p = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Edge.exe", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, timeout=10, check=True)
    except Exception as exc:
        raise InspectionError(f"Не удалось убедиться, что Solid Edge закрыт: {exc}") from exc
    return '"edge.exe"' in p.stdout.casefold()


def _start_edge():
    import win32com.client
    # Never Dispatch(): do not intentionally attach to someone's working session.
    app = win32com.client.DispatchEx("SolidEdge.Application")
    try:
        app.Visible = False
    except Exception:
        pass
    try:
        app.DisplayAlerts = False
    except Exception:
        pass
    return app


def run_inspection(*, source, protected_root, workspace, os_readonly_confirmed: bool,
                   edge_closed_confirmed: bool, log=print, app_factory=None,
                   running_check=None):
    """Inspect one copy. Precondition: external models are OS-protected READ-ONLY.

    app_factory and running_check allow fake COM tests without Solid Edge.
    """
    if not os_readonly_confirmed:
        raise SafetyError("Сначала подтвердите права ТОЛЬКО НА ЧТЕНИЕ на Чертеж2 И связанных моделях")
    if not edge_closed_confirmed:
        raise SafetyError("Закройте Solid Edge и подтвердите это перед запуском")
    source, root, workspace = ensure_safe_paths(source, protected_root, workspace)
    # DFT archives and their linked ASM files may live on *different* SMB shares.
    # This is informational, not an ACL test. Never treat two share names as equal.
    source_outside_root = not source.is_relative_to(root)
    check = running_check or edge_running
    if check():
        raise SafetyError("Solid Edge уже запущен. Закройте его перед экспериментом")
    trace = []
    def emit(line):
        line = str(line)
        trace.append(line)
        log(line)
    emit("Проверка путей пройдена. Исходный архив используется только для чтения.")
    if source_outside_root:
        emit("ВНИМАНИЕ: исходная ASM вне выбранного Чертеж2 (возможно, другой SMB-ресурс). "
             "Проверка путей НЕ подтверждает права read-only на эту ASM и все связанные модели!")
    source_hash_before = sha256_of(source)
    run_dir, staged, copied_hash = prepare_copy(source, root, workspace)
    emit(f"Изолированная ASM-копия: {staged}")
    emit(f"SHA-256 проверен: {copied_hash[:16]}…")
    metadata = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "source_asm": str(source),
        "protected_root": str(root),
        "source_outside_protected_root": source_outside_root,
        "staged_asm": str(staged),
        "source_sha256_before": source_hash_before,
        "staged_sha256": copied_hash,
        "safety_note": "Solid Edge may dereference external linked models. OS read-only ACLs required.",
    }
    app = doc = None
    initialized = False
    error = None
    try:
        if app_factory is None:
            import pythoncom
            pythoncom.CoInitialize()
            initialized = True
            app = _start_edge()
        else:
            app = app_factory()
        emit("Создан отдельный COM-экземпляр Solid Edge; открываем копию ASM")
        doc = app.Documents.Open(str(staged))
        # Optional draft read-only flag; cannot substitute real filesystem ACL.
        try:
            doc.ReadOnly = True
        except Exception:
            pass
        inspector = AssemblyInspector(log=emit)
        payload = inspector.inspect(doc)
        payload["metadata"] = metadata
        output = write_json_atomic(run_dir, payload)
        emit(f"Результат: {output}")
        return str(output), payload
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        emit("ОШИБКА: " + error)
        write_json_atomic(run_dir, {"status": "FAILED", "message": error,
                                    "traceback": traceback.format_exc(), "metadata": metadata}, "inspection_error.json")
        raise
    finally:
        if doc is not None:
            try:
                doc.Close(False)  # Explicit no-save. No SaveAs, Update or UpdateAll.
            except Exception as exc:
                emit(f"ВНИМАНИЕ: не удалось закрыть копию ASM: {exc}")
        if app is not None:
            try:
                app.Quit()
            except Exception as exc:
                emit(f"ВНИМАНИЕ: не удалось закрыть созданный Solid Edge: {exc}")
        if initialized:
            try:
                import pythoncom
                pythoncom.CoUninitialize()
            except Exception:
                pass
        try:
            after = sha256_of(source)
            if after != source_hash_before:
                emit("ВНИМАНИЕ: хеш исходной ASM изменился ВО ВРЕМЯ эксперимента! Неизвестно кем.")
            else:
                emit("Контроль исходной ASM: SHA-256 не изменился")
        except Exception as exc:
            emit(f"Не удалось повторно прочитать хеш исходной ASM: {exc}")
        try:
            (run_dir / "inspection_trace.log").write_text("\n".join(trace) + "\n", encoding="utf-8")
        except Exception:
            pass
