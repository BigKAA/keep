import enum
import logging
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlmodel import Session, select

from keep.api.bl.enrichments_bl import EnrichmentsBl
from keep.api.models.action_type import ActionType
from keep.api.models.alertmanager_silence import (
    AlertmanagerSilenceCreate,
    AlertmanagerSilenceState,
)
from keep.api.models.db.alert import Alert
from keep.api.models.db.alertmanager_silence import AlertmanagerSilence
from keep.api.models.db.provider import Provider
from keep.api.utils.alertmanager_silence import (
    effective_alert_status,
    is_suppressing_silence,
)
from keep.providers.providers_factory import ProvidersFactory

logger = logging.getLogger(__name__)


class AlertmanagerSilencesBl:
    ERROR_TEXT_LIMIT = 500

    def __init__(self, tenant_id: str, session: Session):
        self.tenant_id = tenant_id
        self.session = session

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @classmethod
    def _format_timestamp(cls, value: datetime) -> str:
        return cls._as_utc(value).isoformat().replace("+00:00", "Z")

    @staticmethod
    def _error_text(error: Exception) -> str:
        return str(error)[: AlertmanagerSilencesBl.ERROR_TEXT_LIMIT]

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
        self, fingerprint: str, provider_id: str, states: tuple[str, ...] | None = None
    ) -> list[AlertmanagerSilence]:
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

    def _rebuild_enrichment(
        self, alert: Alert, user_email: str, action_type: ActionType
    ) -> str:
        silences = self._known_silences(alert.fingerprint, alert.provider_id)
        now = datetime.now(timezone.utc)
        suppressing_silences = [
            silence
            for silence in silences
            if is_suppressing_silence(silence.state, now, self._as_utc(silence.ends_at))
        ]
        alert_status = self._effective_status(alert, suppressing_silences)
        action = (
            "created" if action_type == ActionType.ALERTMANAGER_SILENCE else "deleted"
        )
        enrichment = EnrichmentsBl(self.tenant_id, db=self.session)
        enrichment.enrich_entity(
            fingerprint=alert.fingerprint,
            enrichments={
                "status": alert_status,
                "alertmanagerSilences": [
                    self._enrichment_silence_payload(silence)
                    for silence in suppressing_silences
                ],
            },
            action_type=action_type,
            action_callee=user_email,
            action_description=f"Alertmanager silence {action} by {user_email}",
        )
        return alert_status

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

        existing_silences = self._known_silences(
            fingerprint,
            alert.provider_id,
            (
                AlertmanagerSilenceState.ACTIVE.value,
                AlertmanagerSilenceState.DELETE_PENDING.value,
            ),
        )
        now = datetime.now(timezone.utc)
        duplicate = next(
            (
                silence
                for silence in existing_silences
                if is_suppressing_silence(
                    silence.state, now, self._as_utc(silence.ends_at)
                )
            ),
            None,
        )
        if duplicate:
            raise HTTPException(
                status_code=409,
                detail=self._error_detail(
                    "An active Alertmanager silence already exists for this alert",
                    duplicate,
                    remote_state="active",
                    synchronization_state="already_synchronized",
                ),
            )

        starts_at = datetime.now(timezone.utc)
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
            ends_at=request.ends_at,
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
                ends_at=request.ends_at,
                created_by=user_email,
                comment=silence.comment,
            )
            if not remote_silence_id:
                raise ValueError("Alertmanager returned an empty silence ID")
        except Exception as error:
            silence.last_error = self._error_text(error)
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

        silence.silence_id = str(remote_silence_id)
        silence.state = AlertmanagerSilenceState.ACTIVE.value
        silence.last_error = None
        silence.updated_at = datetime.utcnow()
        self.session.add(silence)
        self.session.commit()
        self.session.refresh(silence)

        try:
            alert_status = self._rebuild_enrichment(
                alert, user_email, ActionType.ALERTMANAGER_SILENCE
            )
        except Exception as error:
            self.session.rollback()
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
        return {
            "providerId": alert.provider_id,
            "providerType": alert.provider_type,
            "alertmanagerConfigured": bool(
                getattr(provider, "alertmanager_configured", False)
            ),
            "alertStatus": self._effective_status(alert, []),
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
            try:
                provider.delete_alertmanager_silence(silence.silence_id)
            except Exception as error:
                silence.state = AlertmanagerSilenceState.DELETE_PENDING.value
                silence.last_error = self._error_text(error)
                silence.updated_at = datetime.utcnow()
                failures.append(silence)
            else:
                silence.state = AlertmanagerSilenceState.DELETED.value
                silence.last_error = None
                silence.updated_at = datetime.utcnow()
            self.session.add(silence)
            self.session.commit()

        try:
            alert_status = self._rebuild_enrichment(
                alert, user_email, ActionType.ALERTMANAGER_UNSILENCE
            )
        except Exception as error:
            self.session.rollback()
            failed_silence = (
                failures[0] if failures else (silences[0] if silences else None)
            )
            if failed_silence:
                failed_silence.last_error = self._error_text(error)
                failed_silence.updated_at = datetime.utcnow()
                self.session.add(failed_silence)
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
