import {
  FormEvent,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import DatePicker from "react-datepicker";
import { addHours, format, isAfter, isSameDay } from "date-fns";
import { Button, Callout, Text } from "@tremor/react";
import { toast } from "react-toastify";
import Modal from "@/components/ui/Modal";
import {
  AlertDto,
  AlertmanagerSilencesResponse,
} from "@/entities/alerts/model";
import {
  buildAlertFingerprintPath,
  useAlerts,
} from "@/entities/alerts/model/useAlerts";
import { KeepApiError } from "@/shared/api";
import { useApi } from "@/shared/lib/hooks/useApi";
import { useRevalidateMultiple } from "@/shared/lib/state-utils";
import { showErrorToast } from "@/shared/ui";
import "react-datepicker/dist/react-datepicker.css";

interface Props {
  alert: AlertDto;
  isOpen: boolean;
  handleClose: () => void;
}

interface AlertmanagerSilenceErrorDetail {
  message: string;
  operationId: string | null;
  silenceId: string | null;
  localState: string | null;
  remoteState: string;
  synchronizationState: string;
  retryable: boolean;
}

interface ActionError {
  message: string;
  detail?: AlertmanagerSilenceErrorDetail;
}

interface ValidationErrors {
  endsAt?: string;
  comment?: string;
}

function getErrorMessage(error: unknown) {
  if (error instanceof KeepApiError) {
    const detail = error.responseJson?.detail;
    if (typeof detail === "string") return detail;
    if (detail && typeof detail.message === "string") return detail.message;
  }
  return error instanceof Error ? error.message : "Unknown error";
}

function getActionError(error: unknown, fallback: string): ActionError {
  const message = getErrorMessage(error);
  if (error instanceof KeepApiError) {
    const detail = error.responseJson?.detail;
    if (detail && typeof detail === "object" && !Array.isArray(detail)) {
      return { message, detail: detail as AlertmanagerSilenceErrorDetail };
    }
  }
  return { message: message || fallback };
}

export function AlertmanagerSilenceModal({
  alert,
  isOpen,
  handleClose,
}: Props) {
  const api = useApi();
  const { alertsMutator } = useAlerts();
  const revalidateMultiple = useRevalidateMultiple();
  const [silences, setSilences] = useState<AlertmanagerSilencesResponse | null>(
    null
  );
  const [isLoading, setIsLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<ActionError | null>(null);
  const [selectedDateTime, setSelectedDateTime] = useState<Date | null>(null);
  const [comment, setComment] = useState("");
  const [validationErrors, setValidationErrors] = useState<ValidationErrors>(
    {}
  );
  const [isSubmitting, setIsSubmitting] = useState(false);
  const mutationInFlightRef = useRef(false);
  const loadGenerationRef = useRef(0);
  const datePickerRef = useRef<DatePicker>(null);
  const commentRef = useRef<HTMLTextAreaElement>(null);
  const id = useId();
  const endsAtId = `${id}-ends-at`;
  const endsAtHintId = `${id}-ends-at-hint`;
  const endsAtErrorId = `${id}-ends-at-error`;
  const commentId = `${id}-comment`;
  const commentErrorId = `${id}-comment-error`;
  const silenceUrl = buildAlertFingerprintPath(
    alert.fingerprint,
    "/alertmanager-silence"
  );

  const loadSilences = useCallback(async () => {
    const generation = ++loadGenerationRef.current;
    setSilences(null);
    setIsLoading(true);
    setLoadError(null);
    try {
      const response = await api.get<AlertmanagerSilencesResponse>(silenceUrl);
      if (generation === loadGenerationRef.current) {
        setSilences(response);
      }
    } catch (error) {
      if (generation === loadGenerationRef.current) {
        setLoadError(getErrorMessage(error));
      }
    } finally {
      if (generation === loadGenerationRef.current) {
        setIsLoading(false);
      }
    }
  }, [api, silenceUrl]);

  useEffect(() => {
    if (!isOpen) return;
    setSelectedDateTime(addHours(new Date(), 1));
    setComment("");
    setValidationErrors({});
    setActionError(null);
    void loadSilences();
  }, [isOpen, alert.fingerprint, loadSilences]);

  const clearAndClose = () => {
    setSelectedDateTime(null);
    setComment("");
    setValidationErrors({});
    setActionError(null);
    setLoadError(null);
    handleClose();
  };

  const revalidateAlerts = async () => {
    await alertsMutator();
    await revalidateMultiple(["/preset"]);
  };

  const handleCreate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (mutationInFlightRef.current) return;
    const endsAt = selectedDateTime;
    const errors: ValidationErrors = {};
    if (!endsAt) {
      errors.endsAt = "Ends at is required.";
    } else if (!Number.isFinite(endsAt.getTime()) || endsAt <= new Date()) {
      errors.endsAt = "Ends at must be a finite time in the future.";
    }
    if (!comment.trim()) {
      errors.comment = "Comment is required.";
    }

    setValidationErrors(errors);
    setActionError(null);
    if (errors.endsAt) {
      datePickerRef.current?.setFocus();
      return;
    }
    if (errors.comment) {
      commentRef.current?.focus();
      return;
    }
    if (!endsAt) return;

    mutationInFlightRef.current = true;
    setIsSubmitting(true);
    try {
      try {
        await api.post(silenceUrl, {
          endsAt: endsAt.toISOString(),
          comment: comment.trim(),
        });
      } catch (error) {
        const parsedError = getActionError(
          error,
          "Failed to create Alertmanager silence."
        );
        setActionError(parsedError);
        showErrorToast(error, parsedError.message);
        return;
      }

      toast.success("Alertmanager silence created successfully!", {
        position: "top-right",
      });
      clearAndClose();
      try {
        await revalidateAlerts();
      } catch {
        toast.warning(
          "Alertmanager silence was created, but alerts and presets could not be refreshed. Refresh the page to update the view.",
          { position: "top-right" }
        );
      }
    } finally {
      mutationInFlightRef.current = false;
      setIsSubmitting(false);
    }
  };

  const handleRestore = async () => {
    if (mutationInFlightRef.current) return;
    mutationInFlightRef.current = true;
    setIsSubmitting(true);
    setActionError(null);
    try {
      try {
        await api.delete(silenceUrl);
      } catch (error) {
        const parsedError = getActionError(
          error,
          "Failed to restore Alertmanager silence."
        );
        setActionError(parsedError);
        showErrorToast(error, parsedError.message);
        return;
      }

      toast.success("Alertmanager silence restored successfully!", {
        position: "top-right",
      });
      clearAndClose();
      try {
        await revalidateAlerts();
      } catch {
        toast.warning(
          "Alertmanager silence was restored, but alerts and presets could not be refreshed. Refresh the page to update the view.",
          { position: "top-right" }
        );
      }
    } finally {
      mutationInFlightRef.current = false;
      setIsSubmitting(false);
    }
  };

  const filterPassedTime = (time: Date) => {
    const now = new Date();
    return !isSameDay(now, time) || isAfter(time, now);
  };

  if (!isOpen) return null;

  return (
    <Modal
      isOpen={isOpen}
      onClose={clearAndClose}
      title="Alertmanager silence"
      beforeTitle={alert.name}
      description="Create a finite silence or restore all known silences for this alert."
      className="!max-w-2xl overflow-visible"
    >
      <div className="space-y-4">
        <section aria-labelledby={`${id}-current-silences`}>
          <h2 id={`${id}-current-silences`} className="font-semibold">
            Current silences
          </h2>
          {isLoading && <Text>Loading Alertmanager silences...</Text>}
          {loadError && (
            <Callout color="red" title="Failed to load Alertmanager silences.">
              {loadError}
            </Callout>
          )}
          {silences && (
            <div className="mt-2 space-y-2">
              <Text>Alert status: {silences.alertStatus}</Text>
              {silences.silences.length === 0 ? (
                <Text>No Alertmanager silences.</Text>
              ) : (
                <ul className="space-y-2" aria-label="Alertmanager silences">
                  {silences.silences.map((silence) => (
                    <li
                      key={silence.operationId}
                      className="rounded-md border border-gray-200 p-3 text-sm"
                    >
                      <div className="flex justify-between gap-2">
                        <span className="font-medium">
                          {silence.silenceId || "Remote ID pending"}
                        </span>
                        <span>{silence.status}</span>
                      </div>
                      <dl className="mt-2 space-y-1 text-gray-600">
                        <div>
                          <dt className="inline">Operation ID: </dt>
                          <dd className="inline">{silence.operationId}</dd>
                        </div>
                        <div>
                          <dt className="inline">Starts at: </dt>
                          <dd className="inline">
                            {format(
                              new Date(silence.startsAt),
                              "MMM d, yyyy HH:mm"
                            )}
                          </dd>
                        </div>
                        <div>
                          <dt className="inline">Ends at: </dt>
                          <dd className="inline">
                            {format(
                              new Date(silence.endsAt),
                              "MMM d, yyyy HH:mm"
                            )}
                          </dd>
                        </div>
                      </dl>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </section>

        {actionError && (
          <div
            role="alert"
            className="rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-700"
          >
            <p className="font-medium">{actionError.message}</p>
            {actionError.detail && (
              <ul className="mt-2 space-y-1">
                <li>
                  Synchronization state:{" "}
                  {actionError.detail.synchronizationState}
                </li>
                {actionError.detail.operationId && (
                  <li>Operation ID: {actionError.detail.operationId}</li>
                )}
                {actionError.detail.silenceId && (
                  <li>Silence ID: {actionError.detail.silenceId}</li>
                )}
                {actionError.detail.localState && (
                  <li>Local state: {actionError.detail.localState}</li>
                )}
                <li>Remote state: {actionError.detail.remoteState}</li>
                <li>
                  Retryable: {actionError.detail.retryable ? "Yes" : "No"}
                </li>
              </ul>
            )}
          </div>
        )}

        <form onSubmit={handleCreate} noValidate className="space-y-4">
          <div>
            <label
              htmlFor={endsAtId}
              className="block text-sm font-medium after:content-['_*'] after:text-red-500"
            >
              Ends at
            </label>
            <p id={endsAtHintId} className="mb-1 text-xs text-gray-500">
              Choose a finite time in the future.
            </p>
            <DatePicker
              ref={datePickerRef}
              id={endsAtId}
              name="endsAt"
              selected={selectedDateTime}
              onChange={(date) => {
                setSelectedDateTime(date);
                setValidationErrors((errors) => ({
                  ...errors,
                  endsAt: undefined,
                }));
              }}
              showTimeSelect
              timeFormat="p"
              timeIntervals={15}
              timeCaption="Time"
              dateFormat="MMMM d, yyyy h:mm:ss aa"
              filterTime={filterPassedTime}
              required
              ariaRequired="true"
              ariaInvalid={validationErrors.endsAt ? "true" : "false"}
              ariaDescribedBy={
                validationErrors.endsAt
                  ? `${endsAtHintId} ${endsAtErrorId}`
                  : endsAtHintId
              }
              wrapperClassName="w-full"
              className="w-full rounded-md border border-gray-300 p-2"
            />
            {validationErrors.endsAt && (
              <p id={endsAtErrorId} className="mt-1 text-sm text-red-600">
                {validationErrors.endsAt}
              </p>
            )}
          </div>

          <div>
            <label
              htmlFor={commentId}
              className="block text-sm font-medium after:content-['_*'] after:text-red-500"
            >
              Comment
            </label>
            <textarea
              ref={commentRef}
              id={commentId}
              name="comment"
              value={comment}
              onChange={(event) => {
                setComment(event.target.value);
                setValidationErrors((errors) => ({
                  ...errors,
                  comment: undefined,
                }));
              }}
              required
              rows={3}
              aria-invalid={validationErrors.comment ? "true" : "false"}
              aria-describedby={
                validationErrors.comment ? commentErrorId : undefined
              }
              className="mt-1 w-full rounded-md border border-gray-300 p-2"
            />
            {validationErrors.comment && (
              <p id={commentErrorId} className="mt-1 text-sm text-red-600">
                {validationErrors.comment}
              </p>
            )}
          </div>

          <div aria-live="polite" className="text-sm text-red-600">
            {(validationErrors.endsAt || validationErrors.comment) &&
              "The form contains errors. Review the highlighted fields."}
          </div>

          <div className="flex flex-wrap justify-end gap-2">
            <Button
              type="button"
              variant="secondary"
              color="gray"
              onClick={clearAndClose}
              disabled={isSubmitting}
            >
              Cancel
            </Button>
            <Button
              type="button"
              variant="secondary"
              color="orange"
              onClick={handleRestore}
              loading={isSubmitting}
              disabled={isSubmitting}
            >
              Restore Alertmanager silence
            </Button>
            <Button
              type="submit"
              color="orange"
              loading={isSubmitting}
              disabled={isSubmitting}
            >
              Create silence
            </Button>
          </div>
        </form>
      </div>
    </Modal>
  );
}
