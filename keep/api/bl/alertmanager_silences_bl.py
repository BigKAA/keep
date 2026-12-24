import enum
import logging
import re
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import case, or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from keep.api.bl.enrichments_bl import EnrichmentsBl
from keep.api.consts import fingerprints_for_poll_payload
from keep.api.core.db import (
    get_alerts_by_fingerprint,
    get_enrichment_with_session,
    get_session_sync,
)
from keep.api.core.dependencies import get_pusher_client
from keep.api.core.elastic import ElasticClient
from keep.api.models.action_type import ActionType
from keep.api.models.alert import AlertStatus
from keep.api.models.alertmanager_silence import (
    AlertmanagerSilenceCreate,
    AlertmanagerSilenceState,
)
from keep.api.models.db.alert import Alert, AlertEnrichment, LastAlert
from keep.api.models.db.alertmanager_silence import AlertmanagerSilence
from keep.api.models.db.provider import Provider
from keep.api.utils.alertmanager_silence import (
    effective_alert_status,
    is_suppressing_silence,
)
from keep.api.utils.enrichment_helpers import (
    convert_db_alerts_to_dto_alerts,
    effective_alertmanager_status,
)
from keep.providers.providers_factory import ProvidersFactory

logger = logging.getLogger(__name__)


class AlertmanagerSilencesBl:
    ERROR_TEXT_LIMIT = 500
    RECONCILIATION_PROVIDER_BATCH_SIZE = 10
    RECONCILIATION_OPERATION_BATCH_SIZE = 100
    RECONCILIATION_NOTIFICATION_BATCH_SIZE = 100
    _provider_cursor = 0
    _operation_cursors = {}
    _notification_cursors = {}

    def __init__(self, tenant_id: str, session: Session):
        self.tenant_id = tenant_id
        self.session = session
        self._silence_cache: dict[str, list[AlertmanagerSilence]] = {}

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @classmethod
    def _format_timestamp(cls, value: datetime) -> str:
        return cls._as_utc(value).isoformat().replace("+00:00", "Z")

    @staticmethod
    def _error_text(error: Exception, provider=None) -> str:
        text = re.sub(
            r"\b(https?://)[^/\s]+@",
            r"\1[redacted]@",
            str(error),
        )
        config = getattr(provider, "authentication_config", None)
        for field in ("alertmanager_username", "alertmanager_password"):
            value = getattr(config, field, None)
            if isinstance(value, str) and value:
                text = text.replace(value, "[redacted]")
        return text[: AlertmanagerSilencesBl.ERROR_TEXT_LIMIT]

    @staticmethod
    def _error_detail(
        message: str,
        silence: AlertmanagerSilence | None = None,
        local_state: str | None = None,
        remote_state: str = "unknown",
        retryable: bool = False,
        synchronization_state: str = "not_started",
    ) -> dict:
        return {
            "message": message,
            "operationId": str(silence.operation_id) if silence else None,
            "silenceId": silence.silence_id if silence else None,
            "localState": silence.state if silence else local_state,
            "remoteState": remote_state,
            "synchronizationState": synchronization_state,
            "retryable": retryable,
        }

    def _get_alert(self, fingerprint: str) -> Alert:
        alert = self.session.exec(
            select(Alert)
            .where(
                Alert.tenant_id == self.tenant_id,
                Alert.fingerprint == fingerprint,
            )
            .order_by(Alert.timestamp.desc())
        ).first()
        if not alert:
            raise HTTPException(status_code=404, detail="Alert not found")
        return alert

    def _get_provider(self, alert: Alert):
        installed_provider = self.session.exec(
            select(Provider).where(
                Provider.tenant_id == self.tenant_id,
                Provider.id == alert.provider_id,
                Provider.type == alert.provider_type,
            )
        ).first()
        if not installed_provider:
            raise HTTPException(status_code=404, detail="Provider not found")
        try:
            return ProvidersFactory.get_installed_provider(
                tenant_id=self.tenant_id,
                provider_id=alert.provider_id,
                provider_type=alert.provider_type,
            )
        except Exception as error:
            logger.error(
                "Failed to load Alertmanager provider",
                extra={
                    "tenant_id": self.tenant_id,
                    "provider_id": alert.provider_id,
                    "error_type": type(error).__name__,
                },
            )
            raise HTTPException(
                status_code=500,
                detail=self._error_detail(
                    "Failed to load Alertmanager provider",
                    retryable=True,
                    synchronization_state="provider_unavailable",
                ),
            ) from None

    @staticmethod
    def _require_alertmanager(provider) -> None:
        if not getattr(provider, "alertmanager_configured", False):
            raise HTTPException(
                status_code=400,
                detail=AlertmanagerSilencesBl._error_detail(
                    "Alertmanager is not configured for the alert provider",
                    synchronization_state="not_configured",
                ),
            )

    @staticmethod
    def _source_identity(alert: Alert) -> tuple[dict[str, str], str]:
        source_labels = alert.event.get("sourceLabels")
        source_fingerprint = alert.event.get("sourceFingerprint")
        if (
            not isinstance(source_labels, dict)
            or not source_labels
            or not isinstance(source_fingerprint, str)
            or not source_fingerprint.strip()
        ):
            raise HTTPException(
                status_code=400,
                detail=AlertmanagerSilencesBl._error_detail(
                    "Alert has no preserved Alertmanager source identity",
                    synchronization_state="source_identity_missing",
                ),
            )
        return source_labels, source_fingerprint

    def _known_silences(
        self,
        fingerprint: str,
        provider_id: str,
        states: tuple[str, ...] | None = None,
        for_update: bool = False,
    ) -> list[AlertmanagerSilence]:
        if provider_id in self._silence_cache and not for_update:
            rows = [
                silence
                for silence in self._silence_cache[provider_id]
                if silence.fingerprint == fingerprint
            ]
            if states:
                rows = [silence for silence in rows if silence.state in states]
            return rows
        query = (
            select(AlertmanagerSilence)
            .where(
                AlertmanagerSilence.tenant_id == self.tenant_id,
                AlertmanagerSilence.provider_id == provider_id,
                AlertmanagerSilence.fingerprint == fingerprint,
            )
            .order_by(AlertmanagerSilence.created_at, AlertmanagerSilence.operation_id)
        )
        if states:
            query = query.where(AlertmanagerSilence.state.in_(states))
        if for_update:
            query = query.with_for_update()
        return list(self.session.exec(query).all())

    def _effective_status(
        self, alert: Alert, silences: list[AlertmanagerSilence]
    ) -> str:
        now = datetime.now(timezone.utc)
        suppressing_states = [
            silence.state
            for silence in silences
            if is_suppressing_silence(silence.state, now, self._as_utc(silence.ends_at))
        ]
        source_status = alert.event.get("status", "firing")
        if isinstance(source_status, enum.Enum):
            source_status = source_status.value
        return effective_alert_status(str(source_status), suppressing_states)

    def _silence_payload(
        self,
        silence: AlertmanagerSilence,
        alert: Alert,
        alert_status: str | None = None,
    ) -> dict:
        effective_status = alert_status or self._effective_status(alert, [silence])
        return {
            "operationId": str(silence.operation_id),
            "silenceId": silence.silence_id,
            "fingerprint": silence.fingerprint,
            "providerId": silence.provider_id,
            "startsAt": self._format_timestamp(silence.starts_at),
            "endsAt": self._format_timestamp(silence.ends_at),
            "status": silence.state,
            "alertStatus": effective_status,
        }

    def _enrichment_silence_payload(self, silence: AlertmanagerSilence) -> dict:
        return {
            "operationId": str(silence.operation_id),
            "silenceId": silence.silence_id,
            "status": silence.state,
            "startsAt": self._format_timestamp(silence.starts_at),
            "endsAt": self._format_timestamp(silence.ends_at),
        }

    @staticmethod
    def _independent_alert_status(alert: Alert, enrichments: dict) -> str:
        source_status = alert.event.get("status", AlertStatus.FIRING.value)
        source_status = getattr(source_status, "value", source_status)
        if source_status == AlertStatus.RESOLVED.value:
            return AlertStatus.RESOLVED.value

        enriched_status = enrichments.get("status")
        enriched_status = getattr(enriched_status, "value", enriched_status)
        if enriched_status and enriched_status != AlertStatus.SUPPRESSED.value:
            return str(enriched_status)

        if source_status not in (
            AlertStatus.FIRING.value,
            AlertStatus.SUPPRESSED.value,
        ):
            return str(source_status)

        previous_status = enrichments.get("alertmanagerPreviousStatus")
        if previous_status:
            return str(previous_status)
        return str(source_status)

    def _lock_alert_for_enrichment(self, alert: Alert) -> None:
        if self.session.bind.dialect.name == "sqlite":
            self.session.execute(
                update(Alert)
                .where(Alert.id == alert.id)
                .values(timestamp=Alert.timestamp)
            )
        else:
            self.session.exec(
                select(Alert).where(Alert.id == alert.id).with_for_update()
            ).one()

    def _rebuild_enrichment(
        self, alert: Alert, user_email: str, action_type: ActionType
    ) -> str:
        self.session.commit()
        self._lock_alert_for_enrichment(alert)
        silences = self._known_silences(
            alert.fingerprint, alert.provider_id, for_update=True
        )
        now = datetime.now(timezone.utc)
        suppressing_silences = [
            silence
            for silence in silences
            if is_suppressing_silence(silence.state, now, self._as_utc(silence.ends_at))
        ]
        existing = self.session.exec(
            select(AlertEnrichment)
            .where(
                AlertEnrichment.tenant_id == self.tenant_id,
                AlertEnrichment.alert_fingerprint == alert.fingerprint,
            )
            .with_for_update()
        ).first()
        existing_enrichments = existing.enrichments if existing else {}
        independent_status = self._independent_alert_status(alert, existing_enrichments)
        silence_payloads = [
            self._enrichment_silence_payload(silence)
            for silence in suppressing_silences
        ]
        alert_status = effective_alertmanager_status(
            alert.event.get("status", AlertStatus.FIRING.value),
            {
                "status": independent_status,
                "alertmanagerSilences": silence_payloads,
            },
        )
        if (
            not suppressing_silences
            and existing
            and "alertmanagerPreviousStatus" in existing.enrichments
        ):
            cleaned_enrichments = existing.enrichments.copy()
            cleaned_enrichments.pop("alertmanagerPreviousStatus")
            existing.enrichments = cleaned_enrichments
            self.session.add(existing)
        enrichment_fields = {
            "status": alert_status,
            "alertmanagerSilences": silence_payloads,
        }
        if suppressing_silences:
            enrichment_fields["alertmanagerPreviousStatus"] = independent_status
        action = (
            "created" if action_type == ActionType.ALERTMANAGER_SILENCE else "deleted"
        )
        enrichment = EnrichmentsBl(self.tenant_id, db=self.session)
        enrichment.enrich_entity(
            fingerprint=alert.fingerprint,
            enrichments=enrichment_fields,
            action_type=action_type,
            action_callee=user_email,
            action_description=f"Alertmanager silence {action} by {user_email}",
        )
        return alert_status

    @staticmethod
    def _parse_remote_datetime(value) -> datetime:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Alertmanager timestamp is missing")
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @classmethod
    def _remote_silence_snapshot(cls, payload) -> dict[str, dict]:
        if not isinstance(payload, list):
            raise ValueError("Alertmanager silences response is not a list")
        snapshot = {}
        for silence in payload:
            if not isinstance(silence, dict):
                raise ValueError("Alertmanager silence is not an object")
            silence_id = silence.get("id")
            if not isinstance(silence_id, str) or not silence_id.strip():
                raise ValueError("Alertmanager silence ID is missing")
            if silence_id in snapshot:
                raise ValueError("Alertmanager silence ID is duplicated")
            if not isinstance(silence.get("matchers"), list):
                raise ValueError("Alertmanager silence matchers are missing")
            snapshot[silence_id] = {
                **silence,
                "_starts_at": cls._parse_remote_datetime(silence.get("startsAt")),
                "_ends_at": cls._parse_remote_datetime(silence.get("endsAt")),
            }
        return snapshot

    @staticmethod
    def _remote_alert_snapshot(payload) -> list[dict]:
        if not isinstance(payload, list):
            raise ValueError("Alertmanager alerts response is not a list")
        if not all(isinstance(alert, dict) for alert in payload):
            raise ValueError("Alertmanager alert is not an object")
        return payload

    def _operational_silence_query(self, provider_id: str):
        return (
            select(AlertmanagerSilence)
            .where(
                AlertmanagerSilence.tenant_id == self.tenant_id,
                AlertmanagerSilence.provider_id == provider_id,
                or_(
                    AlertmanagerSilence.state.in_(
                        (
                            AlertmanagerSilenceState.CREATING.value,
                            AlertmanagerSilenceState.ACTIVE.value,
                            AlertmanagerSilenceState.DELETE_PENDING.value,
                        )
                    ),
                    AlertmanagerSilence.local_sync_pending.is_(True),
                ),
            )
            .order_by(
                AlertmanagerSilence.created_at,
                AlertmanagerSilence.operation_id,
            )
        )

    def _provider_silences(self, provider_id: str) -> list[AlertmanagerSilence]:
        if provider_id not in self._silence_cache:
            self._silence_cache[provider_id] = list(
                self.session.exec(self._operational_silence_query(provider_id)).all()
            )
        return self._silence_cache[provider_id]

    def _latest_provider_alerts(self, provider_id: str) -> list[Alert]:
        return list(
            self.session.exec(
                select(Alert)
                .join(LastAlert, LastAlert.alert_id == Alert.id)
                .where(
                    LastAlert.tenant_id == self.tenant_id,
                    Alert.provider_id == provider_id,
                )
            ).all()
        )

    @staticmethod
    def _alert_lookup(local_alerts: list[Alert]) -> tuple[dict, dict, dict]:
        source_fingerprints = {}
        keep_fingerprints = {}
        source_labels = {}
        for alert in local_alerts:
            source_fingerprints.setdefault(
                alert.event.get("sourceFingerprint"), []
            ).append(alert)
            keep_fingerprints.setdefault(alert.fingerprint, []).append(alert)
            labels = alert.event.get("sourceLabels")
            if isinstance(labels, dict) and labels:
                source_labels.setdefault(tuple(sorted(labels.items())), []).append(
                    alert
                )
        return source_fingerprints, keep_fingerprints, source_labels

    @staticmethod
    def _match_remote_alert(
        lookup: tuple[dict, dict, dict], remote_alert: dict
    ) -> Alert | None:
        source_fingerprints, keep_fingerprints, source_labels = lookup
        remote_fingerprint = remote_alert.get("fingerprint")
        if isinstance(remote_fingerprint, str) and remote_fingerprint.strip():
            source_matches = source_fingerprints.get(remote_fingerprint, [])
            if len(source_matches) == 1:
                return source_matches[0]
            if len(source_matches) > 1:
                return None
            keep_matches = keep_fingerprints.get(remote_fingerprint, [])
            if len(keep_matches) == 1:
                return keep_matches[0]
            if len(keep_matches) > 1:
                return None

        remote_labels = remote_alert.get("labels")
        if not isinstance(remote_labels, dict) or not remote_labels:
            return None
        label_matches = source_labels.get(tuple(sorted(remote_labels.items())), [])
        return label_matches[0] if len(label_matches) == 1 else None

    @staticmethod
    def _apply_remote_fields(
        silence: AlertmanagerSilence,
        remote: dict,
        source_fingerprint: str | None = None,
    ) -> bool:
        values = {
            "source_fingerprint": source_fingerprint or silence.source_fingerprint,
            "matchers": remote["matchers"],
            "starts_at": remote["_starts_at"].replace(tzinfo=None),
            "ends_at": remote["_ends_at"].replace(tzinfo=None),
            "created_by": remote.get("createdBy") or "alertmanager",
            "comment": remote.get("comment") or "",
        }
        changed = False
        for field, value in values.items():
            if getattr(silence, field) != value:
                setattr(silence, field, value)
                changed = True
        return changed

    @staticmethod
    def _apply_remote_state(silence: AlertmanagerSilence, remote: dict) -> bool:
        if (
            silence.state == AlertmanagerSilenceState.DELETE_PENDING.value
            or silence.delete_requested
        ):
            return False
        state = (
            AlertmanagerSilenceState.EXPIRED.value
            if remote["_ends_at"] <= datetime.now(timezone.utc)
            else AlertmanagerSilenceState.ACTIVE.value
        )
        if silence.state == state:
            return False
        silence.state = state
        return True

    def _recover_creating_operations(
        self, provider_id: str, remote_silences: dict[str, dict]
    ) -> set[str]:
        affected = set()
        for silence in self._provider_silences(provider_id):
            if (
                silence.state != AlertmanagerSilenceState.CREATING.value
                or silence.silence_id
            ):
                continue
            marker = f"keep-operation-id: {silence.operation_id}"
            matches = [
                remote
                for remote in remote_silences.values()
                if marker in (remote.get("comment") or "")
            ]
            if len(matches) != 1:
                continue
            remote = matches[0]
            managed = self._find_remote_silence(
                provider_id, silence.fingerprint, remote["id"]
            )
            if managed and managed.operation_id != silence.operation_id:
                self._merge_remote_identity_conflict(silence, managed)
                affected.add(silence.fingerprint)
                continue
            changed = self._apply_remote_fields(silence, remote)
            silence.silence_id = remote["id"]
            changed = self._apply_remote_state(silence, remote) or changed
            silence.last_error = None
            silence.updated_at = datetime.utcnow()
            self.session.add(silence)
            try:
                self.session.commit()
            except IntegrityError:
                self.session.rollback()
                managed = self._query_remote_identity(
                    silence.fingerprint, provider_id, remote["id"]
                )
                self.session.refresh(silence)
                self._merge_remote_identity_conflict(silence, managed)
            affected.add(silence.fingerprint)
            if changed:
                logger.debug(
                    "Recovered Alertmanager silence creation",
                    extra={"operation_id": str(silence.operation_id)},
                )
        return affected

    def _rotating_batch(self, rows, budget, cursors, key):
        rows = list(rows)
        if len(rows) <= budget:
            cursors[key] = 0
            return rows
        start = cursors.get(key, 0) % len(rows)
        cursors[key] = (start + budget) % len(rows)
        return (rows + rows)[start : start + budget]

    def _retry_pending_deletes(
        self, provider, provider_id: str
    ) -> tuple[set[str], set[str]]:
        affected = set()
        deleted_ids = set()
        candidates = [
            silence
            for silence in self._provider_silences(provider_id)
            if silence.state == AlertmanagerSilenceState.DELETE_PENDING.value
            or (
                silence.state
                in (
                    AlertmanagerSilenceState.CREATING.value,
                    AlertmanagerSilenceState.ACTIVE.value,
                )
                and silence.delete_requested
            )
        ]
        candidates = self._rotating_batch(
            candidates,
            self.RECONCILIATION_OPERATION_BATCH_SIZE,
            self._operation_cursors,
            (self.tenant_id, provider_id),
        )
        for silence in candidates:
            if not (
                silence.state == AlertmanagerSilenceState.DELETE_PENDING.value
                or (
                    silence.state
                    in (
                        AlertmanagerSilenceState.CREATING.value,
                        AlertmanagerSilenceState.ACTIVE.value,
                    )
                    and silence.delete_requested
                )
            ):
                continue
            if not silence.silence_id:
                silence.last_error = "Remote silence ID is unknown"
                silence.updated_at = datetime.utcnow()
                self.session.add(silence)
                self.session.commit()
                continue
            try:
                provider.delete_alertmanager_silence(silence.silence_id)
            except Exception as error:
                silence.last_error = self._error_text(error, provider)
                silence.updated_at = datetime.utcnow()
                self.session.add(silence)
                self.session.commit()
                continue
            silence.state = AlertmanagerSilenceState.DELETED.value
            silence.last_error = None
            silence.updated_at = datetime.utcnow()
            self.session.add(silence)
            self.session.commit()
            deleted_ids.add(silence.silence_id)
            affected.add(silence.fingerprint)
        return affected, deleted_ids

    def _mark_missing_remote_silences_deleted(
        self, provider_id: str, remote_silences: dict[str, dict]
    ) -> set[str]:
        affected = set()
        for silence in self._provider_silences(provider_id):
            if (
                silence.state
                not in (
                    AlertmanagerSilenceState.CREATING.value,
                    AlertmanagerSilenceState.ACTIVE.value,
                    AlertmanagerSilenceState.DELETE_PENDING.value,
                )
                or not silence.silence_id
                or silence.silence_id in remote_silences
            ):
                continue
            silence.state = AlertmanagerSilenceState.DELETED.value
            silence.last_error = None
            silence.updated_at = datetime.utcnow()
            self.session.add(silence)
            affected.add(silence.fingerprint)
        self.session.commit()
        return affected

    def _update_known_remote_silences(
        self,
        provider_id: str,
        remote_silences: dict[str, dict],
        deleted_ids: set[str],
    ) -> set[str]:
        affected = set()
        for silence in self._provider_silences(provider_id):
            remote = remote_silences.get(silence.silence_id)
            if not remote or silence.silence_id in deleted_ids:
                continue
            changed = self._apply_remote_fields(silence, remote)
            changed = self._apply_remote_state(silence, remote) or changed
            if not changed:
                continue
            silence.updated_at = datetime.utcnow()
            self.session.add(silence)
            affected.add(silence.fingerprint)
        self.session.commit()
        return affected

    def _find_remote_silence(
        self, provider_id: str, fingerprint: str, silence_id: str
    ) -> AlertmanagerSilence | None:
        cached = next(
            (
                silence
                for silence in self._provider_silences(provider_id)
                if silence.fingerprint == fingerprint
                and silence.silence_id == silence_id
            ),
            None,
        )
        if cached:
            return cached
        terminal = self._query_remote_identity(fingerprint, provider_id, silence_id)
        if terminal:
            self._provider_silences(provider_id).append(terminal)
        return terminal

    def _import_remote_alert_silences(
        self,
        provider_id: str,
        remote_alerts: list[dict],
        remote_silences: dict[str, dict],
        deleted_ids: set[str],
    ) -> set[str]:
        affected = set()
        actionable_alerts = []
        for remote_alert in remote_alerts:
            status = remote_alert.get("status")
            silenced_by = status.get("silencedBy") if isinstance(status, dict) else None
            if isinstance(silenced_by, list) and silenced_by:
                actionable_alerts.append(remote_alert)
        if not actionable_alerts:
            return affected
        lookup = self._alert_lookup(self._latest_provider_alerts(provider_id))
        for remote_alert in actionable_alerts:
            silenced_by = remote_alert["status"]["silencedBy"]
            alert = self._match_remote_alert(lookup, remote_alert)
            if alert is None:
                continue
            for silence_id in silenced_by:
                if not isinstance(silence_id, str) or silence_id in deleted_ids:
                    continue
                remote = remote_silences.get(silence_id)
                if not remote:
                    continue
                source_fingerprint = (
                    remote_alert.get("fingerprint")
                    or alert.event.get("sourceFingerprint")
                    or alert.fingerprint
                )
                silence = self._find_remote_silence(
                    provider_id, alert.fingerprint, silence_id
                )
                is_new = silence is None
                if is_new:
                    silence = AlertmanagerSilence(
                        tenant_id=self.tenant_id,
                        provider_id=provider_id,
                        fingerprint=alert.fingerprint,
                        source_fingerprint=source_fingerprint,
                        silence_id=silence_id,
                        matchers=[],
                        starts_at=datetime.utcnow(),
                        ends_at=datetime.utcnow(),
                        origin="alertmanager",
                        created_by="alertmanager",
                        comment="",
                    )
                if (
                    silence.state == AlertmanagerSilenceState.DELETED.value
                    and silence.delete_requested
                ):
                    continue
                changed = self._apply_remote_fields(
                    silence, remote, source_fingerprint=source_fingerprint
                )
                changed = self._apply_remote_state(silence, remote) or changed
                if (
                    silence.state != AlertmanagerSilenceState.DELETE_PENDING.value
                    and not silence.delete_requested
                    and not silence.local_sync_pending
                ):
                    silence.last_error = None
                if is_new or changed:
                    silence.updated_at = datetime.utcnow()
                    self.session.add(silence)
                    try:
                        self.session.flush()
                        self.session.commit()
                        if is_new:
                            self._provider_silences(provider_id).append(silence)
                    except IntegrityError:
                        self.session.rollback()
                        silence = self._query_remote_identity(
                            alert.fingerprint, provider_id, silence_id
                        )
                        cached = self._provider_silences(provider_id)
                        cached[:] = list(
                            self.session.exec(
                                self._operational_silence_query(provider_id)
                            ).all()
                        )
                        if silence not in cached:
                            cached.append(silence)
                        self._apply_remote_fields(
                            silence, remote, source_fingerprint=source_fingerprint
                        )
                        self._apply_remote_state(silence, remote)
                        silence.updated_at = datetime.utcnow()
                        self.session.add(silence)
                        self.session.commit()
                    affected.add(alert.fingerprint)
        self.session.commit()
        return affected

    def _record_provider_errors(self, provider_id: str, errors: list[str]) -> None:
        if not errors:
            return
        error_text = "; ".join(errors)[: self.ERROR_TEXT_LIMIT]
        for silence in self._provider_silences(provider_id):
            if silence.state not in (
                AlertmanagerSilenceState.CREATING.value,
                AlertmanagerSilenceState.ACTIVE.value,
                AlertmanagerSilenceState.DELETE_PENDING.value,
                AlertmanagerSilenceState.EXPIRED.value,
            ):
                continue
            silence.last_error = error_text
            silence.updated_at = datetime.utcnow()
            self.session.add(silence)
        expired_ids = self.session.exec(
            select(AlertmanagerSilence.operation_id)
            .where(
                AlertmanagerSilence.tenant_id == self.tenant_id,
                AlertmanagerSilence.provider_id == provider_id,
                AlertmanagerSilence.state == AlertmanagerSilenceState.EXPIRED.value,
            )
            .order_by(AlertmanagerSilence.operation_id)
            .limit(self.RECONCILIATION_OPERATION_BATCH_SIZE)
        ).all()
        if expired_ids:
            self.session.execute(
                update(AlertmanagerSilence)
                .where(AlertmanagerSilence.operation_id.in_(expired_ids))
                .values(last_error=error_text, updated_at=datetime.utcnow())
            )
        self.session.commit()

    def _cap_notification_work(self, provider_id: str, affected: set[str]) -> set[str]:
        ordered = sorted(affected)
        batch = self._rotating_batch(
            ordered,
            self.RECONCILIATION_NOTIFICATION_BATCH_SIZE,
            self._notification_cursors,
            (self.tenant_id, provider_id),
        )
        deferred = affected.difference(batch)
        if deferred:
            for silence in self._provider_silences(provider_id):
                if silence.fingerprint in deferred:
                    silence.local_sync_pending = True
                    silence.updated_at = datetime.utcnow()
                    self.session.add(silence)
            self.session.commit()
        return set(batch)

    def _reconcile_provider(self, provider_row: Provider) -> set[str]:
        provider = ProvidersFactory.get_installed_provider(
            tenant_id=self.tenant_id,
            provider_id=provider_row.id,
            provider_type=provider_row.type,
        )
        if not getattr(provider, "alertmanager_configured", False):
            return set()

        remote_alerts = None
        remote_silences = None
        errors = []
        try:
            remote_alerts = self._remote_alert_snapshot(
                provider.get_alertmanager_alerts()
            )
        except Exception as error:
            errors.append(f"alerts snapshot: {self._error_text(error, provider)}")
        try:
            remote_silences = self._remote_silence_snapshot(
                provider.get_alertmanager_silences()
            )
        except Exception as error:
            errors.append(f"silences snapshot: {self._error_text(error, provider)}")

        self.session.rollback()
        affected = {
            silence.fingerprint
            for silence in self._provider_silences(provider_row.id)
            if silence.local_sync_pending
        }
        if remote_silences is not None:
            affected.update(
                self._recover_creating_operations(provider_row.id, remote_silences)
            )
        deleted_affected, deleted_ids = self._retry_pending_deletes(
            provider, provider_row.id
        )
        affected.update(deleted_affected)

        if remote_alerts is not None and remote_silences is not None:
            affected.update(
                self._mark_missing_remote_silences_deleted(
                    provider_row.id, remote_silences
                )
            )
            affected.update(
                self._update_known_remote_silences(
                    provider_row.id, remote_silences, deleted_ids
                )
            )
            affected.update(
                self._import_remote_alert_silences(
                    provider_row.id,
                    remote_alerts,
                    remote_silences,
                    deleted_ids,
                )
            )
        self._record_provider_errors(provider_row.id, errors)
        return self._cap_notification_work(provider_row.id, affected)

    @classmethod
    def _expire_local_silences(cls, session: Session) -> set[tuple[str, str]]:
        now = datetime.now(timezone.utc)
        query = (
            select(AlertmanagerSilence)
            .where(
                AlertmanagerSilence.state.in_(
                    (
                        AlertmanagerSilenceState.CREATING.value,
                        AlertmanagerSilenceState.ACTIVE.value,
                        AlertmanagerSilenceState.DELETE_PENDING.value,
                    )
                ),
                AlertmanagerSilence.ends_at <= now.replace(tzinfo=None),
            )
            .order_by(
                AlertmanagerSilence.created_at,
                AlertmanagerSilence.operation_id,
            )
            .limit(cls.RECONCILIATION_NOTIFICATION_BATCH_SIZE)
        )
        rows = session.exec(query).all()
        affected = set()
        for silence in rows:
            silence.state = AlertmanagerSilenceState.EXPIRED.value
            silence.last_error = None
            silence.updated_at = datetime.utcnow()
            session.add(silence)
            affected.add((silence.tenant_id, silence.fingerprint))
        next_query = query.where(
            AlertmanagerSilence.operation_id.notin_(
                [silence.operation_id for silence in rows]
            )
        )
        next_pending = session.exec(next_query).first()
        if next_pending:
            next_pending.local_sync_pending = True
            next_pending.updated_at = datetime.utcnow()
            session.add(next_pending)
        if affected or next_pending:
            session.commit()
        return affected

    def _mark_local_sync_pending(self, fingerprint: str, error: Exception) -> None:
        rows = self.session.exec(
            select(AlertmanagerSilence).where(
                AlertmanagerSilence.tenant_id == self.tenant_id,
                AlertmanagerSilence.fingerprint == fingerprint,
            )
        ).all()
        for silence in rows:
            silence.local_sync_pending = True
            silence.last_error = self._error_text(error)
            silence.updated_at = datetime.utcnow()
            self.session.add(silence)
        try:
            self.session.commit()
        except Exception:
            self.session.rollback()
            logger.exception("Failed to persist Alertmanager local sync retry marker")

    def _mark_local_sync_complete(self, fingerprint: str) -> None:
        rows = self.session.exec(
            select(AlertmanagerSilence).where(
                AlertmanagerSilence.tenant_id == self.tenant_id,
                AlertmanagerSilence.fingerprint == fingerprint,
                AlertmanagerSilence.local_sync_pending.is_(True),
            )
        ).all()
        for silence in rows:
            silence.local_sync_pending = False
            silence.last_error = None
            silence.updated_at = datetime.utcnow()
            self.session.add(silence)
        if rows:
            self.session.commit()

    def _sync_reconciled_alert(self, fingerprint: str) -> bool:
        try:
            alert = self._get_alert(fingerprint)
            silences = self._known_silences(fingerprint, alert.provider_id)
            now = datetime.now(timezone.utc)
            suppressing = any(
                is_suppressing_silence(
                    silence.state, now, self._as_utc(silence.ends_at)
                )
                for silence in silences
            )
            self._rebuild_enrichment(
                alert,
                "system",
                (
                    ActionType.ALERTMANAGER_SILENCE
                    if suppressing
                    else ActionType.ALERTMANAGER_UNSILENCE
                ),
            )
            self._mark_local_sync_complete(fingerprint)
            return True
        except Exception as error:
            self.session.rollback()
            logger.exception(
                "Failed to rebuild alert after Alertmanager reconciliation",
                extra={"tenant_id": self.tenant_id, "fingerprint": fingerprint},
            )
            self._mark_local_sync_pending(fingerprint, error)
            return False

    @staticmethod
    def _notify_reconciled_alert(
        tenant_id: str, fingerprint: str, session: Session, notify: bool = True
    ) -> None:
        try:
            alerts = get_alerts_by_fingerprint(tenant_id, fingerprint, limit=1)
            if not alerts:
                return
            alert_dto = convert_db_alerts_to_dto_alerts(alerts, session=session)[0]
            try:
                ElasticClient(tenant_id).index_alert(alert=alert_dto)
            except Exception:
                logger.exception(
                    "Failed to push Alertmanager reconciliation to elasticsearch"
                )
            if not notify:
                return
            pusher = get_pusher_client()
            if pusher:
                try:
                    pusher.trigger(
                        f"private-{tenant_id}",
                        "poll-alerts",
                        {"fingerprints": fingerprints_for_poll_payload([fingerprint])},
                    )
                except Exception:
                    logger.exception("Failed to tell client to poll alerts")
        except Exception:
            logger.exception("Failed to notify about Alertmanager reconciliation")

    @classmethod
    def _notify_reconciled_batch(
        cls, tenant_id: str, fingerprints: set[str], session: Session
    ) -> None:
        for fingerprint in sorted(fingerprints):
            cls._notify_reconciled_alert(tenant_id, fingerprint, session, notify=False)
        try:
            pusher = get_pusher_client()
            if pusher:
                pusher.trigger(
                    f"private-{tenant_id}",
                    "poll-alerts",
                    {
                        "fingerprints": fingerprints_for_poll_payload(
                            sorted(fingerprints)
                        )
                    },
                )
        except Exception:
            logger.exception("Failed to tell client to poll alerts")

    @classmethod
    def _cap_global_work(
        cls, session: Session, affected: set[tuple[str, str]]
    ) -> set[tuple[str, str]]:
        ordered = sorted(affected)
        budget = cls.RECONCILIATION_NOTIFICATION_BATCH_SIZE
        if len(ordered) <= budget:
            return affected
        start = cls._notification_cursors.get("global", 0) % len(ordered)
        cls._notification_cursors["global"] = (start + budget) % len(ordered)
        batch = (ordered + ordered)[start : start + budget]
        deferred = set(ordered).difference(batch)
        for tenant_id, fingerprint in deferred:
            rows = session.exec(
                select(AlertmanagerSilence).where(
                    AlertmanagerSilence.tenant_id == tenant_id,
                    AlertmanagerSilence.fingerprint == fingerprint,
                )
            ).all()
            for silence in rows:
                silence.local_sync_pending = True
                silence.updated_at = datetime.utcnow()
                session.add(silence)
        session.commit()
        return set(batch)

    @classmethod
    def run_reconciliation(
        cls, logger: logging.Logger, session: Session | None = None
    ) -> None:
        owns_session = session is None
        session = session or get_session_sync()
        try:
            affected = cls._expire_local_silences(session)

            providers = list(
                session.exec(
                    select(Provider)
                    .where(Provider.type == "prometheus")
                    .order_by(Provider.tenant_id, Provider.id)
                ).all()
            )
            batch_size = cls.RECONCILIATION_PROVIDER_BATCH_SIZE
            provider_count = len(providers)
            if provider_count > batch_size:
                start = cls._provider_cursor % provider_count
                providers = (providers + providers)[start : start + batch_size]
                cls._provider_cursor = (start + batch_size) % provider_count
            clients = {}
            for provider_row in providers:
                client = clients.setdefault(
                    provider_row.tenant_id, cls(provider_row.tenant_id, session)
                )
                try:
                    provider_affected = client._reconcile_provider(provider_row)
                except Exception as error:
                    session.rollback()
                    logger.exception(
                        "Alertmanager reconciliation failed for provider",
                        extra={
                            "tenant_id": provider_row.tenant_id,
                            "provider_id": provider_row.id,
                            "error_type": type(error).__name__,
                        },
                    )
                    try:
                        client._record_provider_errors(
                            provider_row.id, [cls._error_text(error)]
                        )
                    except Exception:
                        session.rollback()
                        logger.exception(
                            "Failed to record Alertmanager reconciliation error"
                        )
                    continue
                for fingerprint in provider_affected:
                    affected.add((provider_row.tenant_id, fingerprint))

            affected = cls._cap_global_work(session, affected)
            for tenant_id, fingerprint in affected:
                client = clients.get(tenant_id) or cls(tenant_id, session)
                client._sync_reconciled_alert(fingerprint)

            by_tenant = {}
            for tenant_id, fingerprint in affected:
                by_tenant.setdefault(tenant_id, set()).add(fingerprint)
            for tenant_id, fingerprints in by_tenant.items():
                cls._notify_reconciled_batch(tenant_id, fingerprints, session)
        except Exception:
            session.rollback()
            logger.exception("Alertmanager reconciliation failed")
        finally:
            if owns_session:
                session.close()

    def _query_remote_identity(
        self, fingerprint: str, provider_id: str, silence_id: str
    ) -> AlertmanagerSilence | None:
        return self.session.exec(
            select(AlertmanagerSilence).where(
                AlertmanagerSilence.tenant_id == self.tenant_id,
                AlertmanagerSilence.provider_id == provider_id,
                AlertmanagerSilence.fingerprint == fingerprint,
                AlertmanagerSilence.silence_id == silence_id,
            )
        ).one_or_none()

    def _merge_remote_identity_conflict(
        self,
        original: AlertmanagerSilence,
        managed: AlertmanagerSilence,
    ) -> AlertmanagerSilence:
        managed.delete_requested = managed.delete_requested or original.delete_requested
        managed.local_sync_pending = True
        if managed.delete_requested:
            managed.state = (
                AlertmanagerSilenceState.DELETE_PENDING.value
                if managed.state == AlertmanagerSilenceState.DELETED.value
                else AlertmanagerSilenceState.CREATING.value
            )
        else:
            managed.state = (
                AlertmanagerSilenceState.EXPIRED.value
                if self._as_utc(managed.ends_at) <= datetime.now(timezone.utc)
                else AlertmanagerSilenceState.ACTIVE.value
            )
        if original.origin == "keep":
            managed.origin = "keep"
        original.state = AlertmanagerSilenceState.DELETED.value
        original.local_sync_pending = False
        original.updated_at = datetime.utcnow()
        managed.updated_at = datetime.utcnow()
        cached = self._silence_cache.get(original.provider_id)
        if cached is not None:
            cached[:] = [
                row
                for row in cached
                if row.operation_id not in (original.operation_id, managed.operation_id)
            ]
            cached.append(managed)
        self.session.add_all([original, managed])
        self.session.commit()
        self.session.refresh(managed)
        return managed

    def _persist_created_remote_id(
        self, silence: AlertmanagerSilence, remote_silence_id: str
    ) -> AlertmanagerSilence:
        statement = (
            update(AlertmanagerSilence)
            .where(AlertmanagerSilence.operation_id == silence.operation_id)
            .values(
                silence_id=remote_silence_id,
                state=case(
                    (
                        AlertmanagerSilence.delete_requested.is_(True),
                        AlertmanagerSilence.state,
                    ),
                    else_=AlertmanagerSilenceState.ACTIVE.value,
                ),
                local_sync_pending=True,
                last_error=None,
                updated_at=datetime.utcnow(),
            )
        )
        try:
            self.session.execute(statement)
            self.session.commit()
            self.session.refresh(silence)
            return silence
        except IntegrityError:
            self.session.rollback()
            managed = self._query_remote_identity(
                silence.fingerprint, silence.provider_id, remote_silence_id
            )
            if managed:
                self.session.refresh(silence)
                return self._merge_remote_identity_conflict(silence, managed)
            detail = self._error_detail(
                "Alertmanager silence was created but local synchronization failed",
                silence,
                remote_state="active",
                retryable=True,
                synchronization_state="remote_confirmed_local_failed",
            )
            detail["silenceId"] = remote_silence_id
            raise HTTPException(status_code=500, detail=detail) from None
        except Exception:
            detail = self._error_detail(
                "Alertmanager silence was created but local synchronization failed",
                silence,
                remote_state="active",
                retryable=True,
                synchronization_state="remote_confirmed_local_failed",
            )
            detail["silenceId"] = remote_silence_id
            self.session.rollback()
            raise HTTPException(status_code=500, detail=detail) from None

    def _find_unexpired_operation(
        self, fingerprint: str, provider_id: str, for_update: bool = False
    ) -> AlertmanagerSilence | None:
        silences = self._known_silences(
            fingerprint,
            provider_id,
            (
                AlertmanagerSilenceState.CREATING.value,
                AlertmanagerSilenceState.ACTIVE.value,
                AlertmanagerSilenceState.DELETE_PENDING.value,
            ),
            for_update=for_update,
        )
        now = datetime.now(timezone.utc)
        return next(
            (silence for silence in silences if self._as_utc(silence.ends_at) > now),
            None,
        )

    def _raise_duplicate_operation(self, silence: AlertmanagerSilence) -> None:
        state_metadata = {
            AlertmanagerSilenceState.CREATING.value: (
                "unknown",
                "remote_unknown",
                True,
            ),
            AlertmanagerSilenceState.ACTIVE.value: (
                "active",
                "already_synchronized",
                False,
            ),
            AlertmanagerSilenceState.DELETE_PENDING.value: (
                "unknown",
                "deletion_pending",
                True,
            ),
        }
        remote_state, synchronization_state, retryable = state_metadata[silence.state]
        raise HTTPException(
            status_code=409,
            detail=self._error_detail(
                "An active Alertmanager silence already exists for this alert",
                silence,
                remote_state=remote_state,
                retryable=retryable,
                synchronization_state=synchronization_state,
            ),
        )

    def _lock_provider_for_create(self, provider_id: str) -> None:
        if self.session.bind.dialect.name == "sqlite":
            self.session.execute(
                update(Provider)
                .where(
                    Provider.tenant_id == self.tenant_id,
                    Provider.id == provider_id,
                )
                .values(installation_time=Provider.installation_time)
            )
        else:
            self.session.exec(
                select(Provider)
                .where(
                    Provider.tenant_id == self.tenant_id,
                    Provider.id == provider_id,
                )
                .with_for_update()
            ).one()

    def create_silence(
        self,
        fingerprint: str,
        request: AlertmanagerSilenceCreate,
        user_email: str,
    ) -> dict:
        alert = self._get_alert(fingerprint)
        provider = self._get_provider(alert)
        self._require_alertmanager(provider)
        source_labels, source_fingerprint = self._source_identity(alert)

        duplicate = self._find_unexpired_operation(fingerprint, alert.provider_id)
        if duplicate:
            self._raise_duplicate_operation(duplicate)

        self._lock_provider_for_create(alert.provider_id)
        duplicate = self._find_unexpired_operation(
            fingerprint, alert.provider_id, for_update=True
        )
        if duplicate:
            self._raise_duplicate_operation(duplicate)

        starts_at = datetime.now(timezone.utc)
        ends_at = self._as_utc(request.ends_at)
        silence = AlertmanagerSilence(
            tenant_id=self.tenant_id,
            provider_id=alert.provider_id,
            fingerprint=fingerprint,
            source_fingerprint=source_fingerprint,
            matchers=[
                {
                    "name": name,
                    "value": value,
                    "isRegex": False,
                    "isEqual": True,
                }
                for name, value in source_labels.items()
            ],
            starts_at=starts_at,
            ends_at=ends_at,
            origin="keep",
            created_by=user_email,
            comment=request.comment,
        )
        silence.comment = (
            f"{request.comment}\nkeep-operation-id: {silence.operation_id}"
        )
        self.session.add(silence)
        self.session.commit()
        self.session.refresh(silence)

        try:
            remote_silence_id = provider.create_alertmanager_silence(
                matchers=silence.matchers,
                starts_at=starts_at,
                ends_at=ends_at,
                created_by=user_email,
                comment=silence.comment,
            )
            if not remote_silence_id:
                raise ValueError("Alertmanager returned an empty silence ID")
        except Exception as error:
            silence.last_error = self._error_text(error, provider)
            silence.updated_at = datetime.utcnow()
            self.session.add(silence)
            self.session.commit()
            logger.warning(
                "Alertmanager silence creation was not confirmed",
                extra={
                    "tenant_id": self.tenant_id,
                    "operation_id": str(silence.operation_id),
                    "error_type": type(error).__name__,
                },
            )
            raise HTTPException(
                status_code=502,
                detail=self._error_detail(
                    "Alertmanager silence creation was not confirmed",
                    silence,
                    remote_state="unknown",
                    retryable=True,
                    synchronization_state="remote_unknown",
                ),
            ) from None

        silence = self._persist_created_remote_id(silence, str(remote_silence_id))

        try:
            alert_status = self._rebuild_enrichment(
                alert, user_email, ActionType.ALERTMANAGER_SILENCE
            )
            silence.local_sync_pending = False
            silence.last_error = None
            silence.updated_at = datetime.utcnow()
            self.session.add(silence)
            self.session.commit()
            self.session.refresh(silence)
        except Exception as error:
            self.session.rollback()
            silence.local_sync_pending = True
            silence.last_error = self._error_text(error)
            silence.updated_at = datetime.utcnow()
            self.session.add(silence)
            self.session.commit()
            logger.error(
                "Alertmanager silence was created but local enrichment failed",
                extra={
                    "tenant_id": self.tenant_id,
                    "operation_id": str(silence.operation_id),
                    "silence_id": silence.silence_id,
                    "error_type": type(error).__name__,
                },
            )
            raise HTTPException(
                status_code=500,
                detail=self._error_detail(
                    "Alertmanager silence was created but local synchronization failed",
                    silence,
                    remote_state="active",
                    retryable=True,
                    synchronization_state="remote_confirmed_local_failed",
                ),
            ) from None

        return self._silence_payload(silence, alert, alert_status)

    def get_silences(self, fingerprint: str) -> dict:
        alert = self._get_alert(fingerprint)
        provider = self._get_provider(alert)
        silences = self._known_silences(fingerprint, alert.provider_id)
        now = datetime.now(timezone.utc)
        suppressing_silences = [
            silence
            for silence in silences
            if is_suppressing_silence(silence.state, now, self._as_utc(silence.ends_at))
        ]
        existing = get_enrichment_with_session(
            session=self.session,
            tenant_id=self.tenant_id,
            fingerprint=fingerprint,
        )
        independent_status = self._independent_alert_status(
            alert, existing.enrichments if existing else {}
        )
        alert_status = effective_alertmanager_status(
            alert.event.get("status", AlertStatus.FIRING.value),
            {
                "status": independent_status,
                "alertmanagerSilences": [
                    self._enrichment_silence_payload(silence)
                    for silence in suppressing_silences
                ],
            },
        )
        return {
            "providerId": alert.provider_id,
            "providerType": alert.provider_type,
            "alertmanagerConfigured": bool(
                getattr(provider, "alertmanager_configured", False)
            ),
            "alertStatus": alert_status,
            "silences": [self._silence_payload(silence, alert) for silence in silences],
        }

    def delete_silences(self, fingerprint: str, user_email: str) -> dict:
        alert = self._get_alert(fingerprint)
        provider = self._get_provider(alert)
        self._require_alertmanager(provider)
        silences = self._known_silences(
            fingerprint,
            alert.provider_id,
            (
                AlertmanagerSilenceState.ACTIVE.value,
                AlertmanagerSilenceState.CREATING.value,
                AlertmanagerSilenceState.DELETE_PENDING.value,
            ),
        )
        for silence in silences:
            silence.delete_requested = True
            if silence.state != AlertmanagerSilenceState.CREATING.value:
                silence.state = AlertmanagerSilenceState.DELETE_PENDING.value
            silence.updated_at = datetime.utcnow()
            self.session.add(silence)
        self.session.commit()

        failures = []
        for silence in silences:
            if not silence.silence_id:
                error = ValueError("Remote silence ID is unknown")
                silence.last_error = str(error)
                failures.append(silence)
                self.session.add(silence)
                self.session.commit()
                continue
            remote_deleted = False
            try:
                provider.delete_alertmanager_silence(silence.silence_id)
            except Exception as error:
                silence.last_error = self._error_text(error, provider)
                silence.updated_at = datetime.utcnow()
                failures.append(silence)
            else:
                remote_deleted = True
                silence.state = AlertmanagerSilenceState.DELETED.value
                silence.last_error = None
                silence.updated_at = datetime.utcnow()
            self.session.add(silence)
            try:
                self.session.commit()
            except Exception:
                detail = self._error_detail(
                    (
                        "Alertmanager silence was deleted but local synchronization failed"
                        if remote_deleted
                        else "Alertmanager silence deletion and local persistence failed"
                    ),
                    silence,
                    remote_state="absent" if remote_deleted else "unknown",
                    retryable=True,
                    synchronization_state=(
                        "remote_confirmed_local_failed"
                        if remote_deleted
                        else "deletion_not_confirmed"
                    ),
                )
                self.session.rollback()
                raise HTTPException(status_code=500, detail=detail) from None

        try:
            alert_status = self._rebuild_enrichment(
                alert, user_email, ActionType.ALERTMANAGER_UNSILENCE
            )
        except Exception as error:
            self.session.rollback()
            failed_silence = (
                failures[0] if failures else (silences[0] if silences else None)
            )
            for silence in silences:
                silence.local_sync_pending = True
                silence.updated_at = datetime.utcnow()
                self.session.add(silence)
            if failed_silence:
                failed_silence.last_error = self._error_text(error)
            self.session.commit()
            raise HTTPException(
                status_code=500,
                detail=self._error_detail(
                    "Remote deletion finished but local synchronization failed",
                    failed_silence,
                    remote_state="unknown" if failures else "absent",
                    retryable=True,
                    synchronization_state="remote_confirmed_local_failed",
                ),
            ) from None

        if failures:
            failed_silence = failures[0]
            raise HTTPException(
                status_code=502,
                detail=self._error_detail(
                    "Alertmanager silence deletion was not fully confirmed",
                    failed_silence,
                    remote_state="unknown",
                    retryable=True,
                    synchronization_state=(
                        "partially_deleted"
                        if len(failures) < len(silences)
                        else "remote_unknown"
                    ),
                ),
            )

        return {"status": "deleted", "alertStatus": alert_status}
