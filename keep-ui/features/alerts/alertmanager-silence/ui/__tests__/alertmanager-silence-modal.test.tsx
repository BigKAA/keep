import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { toast } from "react-toastify";
import { AlertmanagerSilenceModal } from "../alertmanager-silence-modal";
import { AlertMenu } from "@/features/alerts/alert-menu/ui/alert-menu";
import {
  AlertDto,
  AlertmanagerSilencesResponse,
  Status,
} from "@/entities/alerts/model/types";
import { KeepApiError } from "@/shared/api";
import { useApi } from "@/shared/lib/hooks/useApi";
import { useProviders } from "@/utils/hooks/useProviders";
import { useRevalidateMultiple } from "@/shared/lib/state-utils";

const mockAlertsMutator = jest.fn();
const mockRevalidateMultiple = jest.fn();
const mockApi = {
  get: jest.fn(),
  post: jest.fn(),
  delete: jest.fn(),
  isReady: jest.fn(() => true),
};

jest.mock("@/shared/lib/hooks/useApi", () => ({
  useApi: jest.fn(),
}));

jest.mock("@/entities/alerts/model", () => ({
  useAlertRowStyle: jest.fn(() => ["default"]),
}));

jest.mock("@/entities/alerts/model/useAlerts", () => ({
  useAlerts: jest.fn(() => ({ alertsMutator: mockAlertsMutator })),
  buildAlertFingerprintPath:
    jest.requireActual("@/entities/alerts/model/useAlerts")
      .buildAlertFingerprintPath,
}));

jest.mock("@/shared/lib/state-utils", () => ({
  useRevalidateMultiple: jest.fn(),
}));

jest.mock("@/utils/hooks/useProviders", () => ({
  useProviders: jest.fn(),
}));

jest.mock("@/utils/hooks/useLocalStorage", () => ({
  useLocalStorage: jest.fn((_key: string, initialValue: unknown) => [
    initialValue,
    jest.fn(),
  ]),
}));

jest.mock("@/utils/hooks/useExpandedRows", () => ({
  useExpandedRows: jest.fn(() => ({
    isRowExpanded: jest.fn(() => false),
    toggleRowExpanded: jest.fn(),
  })),
}));

jest.mock("react-toastify", () => ({
  toast: Object.assign(jest.fn(), {
    success: jest.fn(),
    error: jest.fn(),
    warning: jest.fn(),
  }),
}));

const alert: AlertDto = {
  id: "alert-1",
  event_id: "event-1",
  name: "High latency",
  status: Status.Firing,
  lastReceived: new Date("2026-12-24T10:00:00.000Z"),
  environment: "production",
  source: ["prometheus"],
  pushed: true,
  fingerprint: "fp-1",
  deleted: false,
  dismissed: false,
  ticket_url: "",
  providerId: "prometheus-main",
  enriched_fields: [],
};

const emptySilences = {
  providerId: "prometheus-main",
  providerType: "prometheus",
  alertmanagerConfigured: true,
  alertStatus: "firing",
  silences: [],
};

const activeSilence = {
  operationId: "operation-1",
  silenceId: "silence-1",
  fingerprint: "fp-1",
  providerId: "prometheus-main",
  startsAt: "2026-12-24T10:00:00Z",
  endsAt: "2026-12-25T10:00:00Z",
  status: "active" as const,
  alertStatus: "suppressed",
};

function installedProvider(overrides: Record<string, unknown> = {}) {
  return {
    id: "prometheus-main",
    type: "prometheus",
    alertmanager_configured: true,
    details: {
      authentication: {},
    },
    ...overrides,
  };
}

function renderModal() {
  const handleClose = jest.fn();
  render(
    <AlertmanagerSilenceModal
      alert={alert}
      isOpen={true}
      handleClose={handleClose}
    />
  );
  return handleClose;
}

function fillValidForm(comment = "Planned maintenance") {
  fireEvent.change(screen.getByLabelText("Ends at"), {
    target: { value: "January 1, 2099 12:00:00 AM" },
  });
  fireEvent.change(screen.getByLabelText("Comment"), {
    target: { value: comment },
  });
}

describe("Alertmanager silence menu visibility", () => {
  function renderMenu(provider: Record<string, unknown>) {
    (useProviders as jest.Mock).mockReturnValue({
      data: { installed_providers: [provider] },
    });
    render(<AlertMenu alert={alert} presetName="feed" isInSidebar={true} />);
  }

  it("shows create and restore actions for the exact configured Prometheus provider", () => {
    renderMenu(installedProvider());

    expect(screen.getByText("Silence in Alertmanager")).toBeInTheDocument();
    expect(
      screen.getByText("Restore Alertmanager silence")
    ).toBeInTheDocument();
  });

  it("uses the non-secret configured flag without URL or credentials", () => {
    renderMenu(installedProvider({ details: undefined }));

    expect(screen.getByText("Silence in Alertmanager")).toBeInTheDocument();
    expect(
      screen.getByText("Restore Alertmanager silence")
    ).toBeInTheDocument();
  });

  it("opens the modal without closing the host sidebar", async () => {
    const toggleSidebar = jest.fn();
    (useProviders as jest.Mock).mockReturnValue({
      data: { installed_providers: [installedProvider()] },
    });
    (useApi as jest.Mock).mockReturnValue(mockApi);
    mockApi.get.mockResolvedValue(emptySilences);
    render(
      <AlertMenu
        alert={alert}
        presetName="feed"
        isInSidebar={true}
        toggleSidebar={toggleSidebar}
      />
    );

    fireEvent.click(screen.getByText("Silence in Alertmanager"));

    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(toggleSidebar).not.toHaveBeenCalled();
  });

  it("hides actions when only the provider type matches", () => {
    renderMenu(installedProvider({ id: "another-prometheus" }));

    expect(
      screen.queryByText("Silence in Alertmanager")
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText("Restore Alertmanager silence")
    ).not.toBeInTheDocument();
  });

  it("hides actions for a non-Prometheus provider with the same id", () => {
    renderMenu(installedProvider({ type: "victoriametrics" }));

    expect(
      screen.queryByText("Silence in Alertmanager")
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText("Restore Alertmanager silence")
    ).not.toBeInTheDocument();
  });

  it("hides actions when Alertmanager is not configured", () => {
    renderMenu(
      installedProvider({
        alertmanager_configured: false,
      })
    );

    expect(
      screen.queryByText("Silence in Alertmanager")
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText("Restore Alertmanager silence")
    ).not.toBeInTheDocument();
  });
});

describe("AlertmanagerSilenceModal", () => {
  beforeEach(() => {
    mockApi.get.mockReset().mockResolvedValue(emptySilences);
    mockApi.post.mockReset();
    mockApi.delete.mockReset();
    mockAlertsMutator.mockReset().mockResolvedValue(undefined);
    mockRevalidateMultiple.mockReset().mockResolvedValue(undefined);
    (toast.success as jest.Mock).mockReset();
    (toast.warning as jest.Mock).mockReset();
    (toast.error as jest.Mock).mockReset();
    (useApi as jest.Mock).mockReturnValue(mockApi);
    (useRevalidateMultiple as jest.Mock).mockReturnValue(
      mockRevalidateMultiple
    );
  });

  it("loads and displays the current alert status and silence list", async () => {
    mockApi.get.mockResolvedValue({
      ...emptySilences,
      alertStatus: "suppressed",
      silences: [
        activeSilence,
        {
          ...activeSilence,
          operationId: "operation-2",
          silenceId: "silence-2",
          status: "delete_pending",
        },
      ],
    });

    renderModal();

    expect(await screen.findByText("silence-1")).toBeInTheDocument();
    expect(screen.getByText("silence-2")).toBeInTheDocument();
    expect(screen.getByText("operation-1")).toBeInTheDocument();
    expect(screen.getByText("delete_pending")).toBeInTheDocument();
    expect(screen.getByText("Alert status: suppressed")).toBeInTheDocument();
    expect(mockApi.get).toHaveBeenCalledWith(
      "/alerts/fp-1/alertmanager-silence"
    );
  });

  it("validates required fields only on submit and links accessible errors", async () => {
    const handleClose = renderModal();
    const endsAt = screen.getByLabelText("Ends at");
    const comment = screen.getByLabelText("Comment");

    expect(endsAt).toHaveAttribute("aria-invalid", "false");
    expect(comment).toHaveAttribute("aria-invalid", "false");
    expect(screen.queryByText("Comment is required.")).not.toBeInTheDocument();

    fireEvent.change(comment, { target: { value: "   " } });
    expect(screen.queryByText("Comment is required.")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Create silence" }));

    expect(await screen.findByText("Comment is required.")).toBeInTheDocument();
    expect(comment).toHaveAttribute("aria-invalid", "true");
    expect(comment.getAttribute("aria-describedby")).toContain(
      screen.getByText("Comment is required.").id
    );
    expect(mockApi.post).not.toHaveBeenCalled();
    expect(handleClose).not.toHaveBeenCalled();

    fireEvent.change(comment, { target: { value: "Investigating" } });
    expect(comment).toHaveAttribute("aria-invalid", "false");
    expect(screen.queryByText("Comment is required.")).not.toBeInTheDocument();
  });

  it("rejects a missing or non-future end time without sending a request", async () => {
    renderModal();
    const endsAt = screen.getByLabelText("Ends at");

    fireEvent.change(endsAt, { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Comment"), {
      target: { value: "Investigating" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create silence" }));

    expect(await screen.findByText("Ends at is required.")).toBeInTheDocument();
    expect(endsAt).toHaveAttribute("aria-invalid", "true");
    expect(mockApi.post).not.toHaveBeenCalled();

    fireEvent.change(endsAt, {
      target: { value: "January 1, 2020 12:00:00 AM" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create silence" }));

    expect(
      await screen.findByText("Ends at must be a finite time in the future.")
    ).toBeInTheDocument();
    expect(mockApi.post).not.toHaveBeenCalled();
  });

  it("posts the exact RFC3339 end time and trimmed comment, then revalidates alerts and presets", async () => {
    mockApi.post.mockResolvedValue(activeSilence);
    const handleClose = renderModal();
    fillValidForm("  Planned maintenance  ");

    fireEvent.click(screen.getByRole("button", { name: "Create silence" }));

    await waitFor(() =>
      expect(mockApi.post).toHaveBeenCalledWith(
        "/alerts/fp-1/alertmanager-silence",
        {
          endsAt: new Date(2099, 0, 1, 0, 0, 0).toISOString(),
          comment: "Planned maintenance",
        }
      )
    );
    await waitFor(() => expect(mockAlertsMutator).toHaveBeenCalledTimes(1));
    expect(mockRevalidateMultiple).toHaveBeenCalledWith(["/preset"]);
    await waitFor(() => expect(handleClose).toHaveBeenCalledTimes(1));
  });

  it("restores all known silences and revalidates alerts and presets", async () => {
    mockApi.get.mockResolvedValue({
      ...emptySilences,
      alertStatus: "suppressed",
      silences: [activeSilence],
    });
    mockApi.delete.mockResolvedValue({
      status: "deleted",
      alertStatus: "firing",
    });
    const handleClose = renderModal();

    fireEvent.click(
      await screen.findByRole("button", {
        name: "Restore Alertmanager silence",
      })
    );

    await waitFor(() =>
      expect(mockApi.delete).toHaveBeenCalledWith(
        "/alerts/fp-1/alertmanager-silence"
      )
    );
    await waitFor(() => expect(mockAlertsMutator).toHaveBeenCalledTimes(1));
    expect(mockRevalidateMultiple).toHaveBeenCalledWith(["/preset"]);
    await waitFor(() => expect(handleClose).toHaveBeenCalledTimes(1));
  });

  it("runs only one create request for repeated submits while pending", async () => {
    let resolveRequest: (value: unknown) => void = () => {};
    mockApi.post.mockReturnValue(
      new Promise((resolve) => {
        resolveRequest = resolve;
      })
    );
    renderModal();
    fillValidForm();
    const form = screen
      .getByRole("button", { name: "Create silence" })
      .closest("form")!;

    act(() => {
      fireEvent.submit(form);
      fireEvent.submit(form);
      fireEvent.submit(form);
    });

    expect(mockApi.post).toHaveBeenCalledTimes(1);
    resolveRequest(activeSilence);
    await waitFor(() => expect(mockAlertsMutator).toHaveBeenCalledTimes(1));
  });

  it("runs only one restore request for repeated clicks while pending", async () => {
    let resolveRequest: (value: unknown) => void = () => {};
    mockApi.delete.mockReturnValue(
      new Promise((resolve) => {
        resolveRequest = resolve;
      })
    );
    renderModal();
    const restoreButton = await screen.findByRole("button", {
      name: "Restore Alertmanager silence",
    });

    act(() => {
      fireEvent.click(restoreButton);
      fireEvent.click(restoreButton);
      fireEvent.click(restoreButton);
    });

    expect(mockApi.delete).toHaveBeenCalledTimes(1);
    resolveRequest({ status: "deleted", alertStatus: "firing" });
    await waitFor(() => expect(mockAlertsMutator).toHaveBeenCalledTimes(1));
  });

  it("reports create invalidation failure as a refresh warning after success", async () => {
    mockApi.post.mockResolvedValue(activeSilence);
    mockAlertsMutator.mockRejectedValue(new Error("SWR failed"));
    const handleClose = renderModal();
    fillValidForm();

    fireEvent.click(screen.getByRole("button", { name: "Create silence" }));

    await waitFor(() =>
      expect(toast.warning).toHaveBeenCalledWith(
        "Alertmanager silence was created, but alerts and presets could not be refreshed. Refresh the page to update the view.",
        expect.anything()
      )
    );
    expect(handleClose).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith(
      "Alertmanager silence created successfully!",
      expect.anything()
    );
    expect(screen.queryByText("SWR failed")).not.toBeInTheDocument();
    expect(mockRevalidateMultiple).not.toHaveBeenCalled();
  });

  it("reports restore invalidation failure as a refresh warning after success", async () => {
    mockApi.delete.mockResolvedValue({
      status: "deleted",
      alertStatus: "firing",
    });
    mockAlertsMutator.mockRejectedValue(new Error("SWR failed"));
    const handleClose = renderModal();

    fireEvent.click(
      await screen.findByRole("button", {
        name: "Restore Alertmanager silence",
      })
    );

    await waitFor(() =>
      expect(toast.warning).toHaveBeenCalledWith(
        "Alertmanager silence was restored, but alerts and presets could not be refreshed. Refresh the page to update the view.",
        expect.anything()
      )
    );
    expect(handleClose).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith(
      "Alertmanager silence restored successfully!",
      expect.anything()
    );
    expect(screen.queryByText("SWR failed")).not.toBeInTheDocument();
    expect(mockRevalidateMultiple).not.toHaveBeenCalled();
  });

  it("keeps the modal open and exposes structured restore failure details", async () => {
    const detail = {
      message: "Alertmanager silence deletion was not fully confirmed",
      operationId: "restore-operation-1",
      silenceId: "restore-silence-1",
      localState: "delete_pending",
      remoteState: "unknown",
      synchronizationState: "partially_deleted",
      retryable: true,
    };
    mockApi.delete.mockRejectedValue(
      new KeepApiError(
        "Request failed",
        "/alerts/fp-1/alertmanager-silence",
        "Try again",
        { detail },
        502
      )
    );
    const handleClose = renderModal();

    fireEvent.click(
      await screen.findByRole("button", {
        name: "Restore Alertmanager silence",
      })
    );

    expect(await screen.findByText(detail.message)).toBeInTheDocument();
    expect(
      screen.getByText("Synchronization state: partially_deleted")
    ).toBeInTheDocument();
    expect(
      screen.getByText("Operation ID: restore-operation-1")
    ).toBeInTheDocument();
    expect(
      screen.getByText("Silence ID: restore-silence-1")
    ).toBeInTheDocument();
    expect(screen.getByText("Remote state: unknown")).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(handleClose).not.toHaveBeenCalled();
    expect(mockAlertsMutator).not.toHaveBeenCalled();
    expect(mockRevalidateMultiple).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("keeps the modal open and exposes structured partial synchronization details", async () => {
    const detail = {
      message:
        "Alertmanager silence was created but local synchronization failed",
      operationId: "operation-9",
      silenceId: "silence-9",
      localState: "active",
      remoteState: "active",
      synchronizationState: "remote_confirmed_local_failed",
      retryable: true,
    };
    mockApi.post.mockRejectedValue(
      new KeepApiError(
        "Request failed",
        "/alerts/fp-1/alertmanager-silence",
        "Try again",
        { detail },
        500
      )
    );
    const handleClose = renderModal();
    fillValidForm();

    fireEvent.click(screen.getByRole("button", { name: "Create silence" }));

    expect(await screen.findByText(detail.message)).toBeInTheDocument();
    expect(
      screen.getByText("Synchronization state: remote_confirmed_local_failed")
    ).toBeInTheDocument();
    expect(screen.getByText("Operation ID: operation-9")).toBeInTheDocument();
    expect(screen.getByText("Silence ID: silence-9")).toBeInTheDocument();
    expect(screen.getByText("Local state: active")).toBeInTheDocument();
    expect(screen.getByText("Remote state: active")).toBeInTheDocument();
    expect(screen.getByText("Retryable: Yes")).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(handleClose).not.toHaveBeenCalled();
    expect(mockAlertsMutator).not.toHaveBeenCalled();
  });

  it("displays list loading errors without closing the modal", async () => {
    mockApi.get.mockRejectedValue(new Error("Alertmanager is unavailable"));
    const handleClose = renderModal();

    expect(
      await screen.findByText("Failed to load Alertmanager silences.")
    ).toBeInTheDocument();
    expect(screen.getByText("Alertmanager is unavailable")).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(handleClose).not.toHaveBeenCalled();
  });
});


describe("Alertmanager silence release hardening", () => {
  beforeEach(() => {
    mockApi.get.mockReset().mockResolvedValue(emptySilences);
    mockApi.post.mockReset();
    mockApi.delete.mockReset();
    mockAlertsMutator.mockReset().mockResolvedValue(undefined);
    mockRevalidateMultiple.mockReset().mockResolvedValue(undefined);
    (toast.success as jest.Mock).mockReset();
    (toast.warning as jest.Mock).mockReset();
    (toast.error as jest.Mock).mockReset();
    (useApi as jest.Mock).mockReturnValue(mockApi);
    (useRevalidateMultiple as jest.Mock).mockReturnValue(
      mockRevalidateMultiple
    );
  });

  it("clears old data and ignores stale GET responses and finally blocks", async () => {
    let resolveStale: (value: AlertmanagerSilencesResponse) => void = () => {};
    let resolveCurrent: (value: AlertmanagerSilencesResponse) => void = () => {};
    mockApi.get
      .mockResolvedValueOnce({
        ...emptySilences,
        silences: [{ ...activeSilence, silenceId: "old-response" }],
      })
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveStale = resolve;
        })
      )
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveCurrent = resolve;
        })
      );
    const handleClose = jest.fn();
    const { rerender } = render(
      <AlertmanagerSilenceModal
        alert={alert}
        isOpen={true}
        handleClose={handleClose}
      />
    );
    expect(await screen.findByText("old-response")).toBeInTheDocument();

    rerender(
      <AlertmanagerSilenceModal
        alert={{ ...alert, fingerprint: "fp-2" }}
        isOpen={true}
        handleClose={handleClose}
      />
    );
    await waitFor(() =>
      expect(screen.queryByText("old-response")).not.toBeInTheDocument()
    );

    rerender(
      <AlertmanagerSilenceModal
        alert={alert}
        isOpen={true}
        handleClose={handleClose}
      />
    );
    act(() => {
      resolveStale({
        ...emptySilences,
        silences: [{ ...activeSilence, silenceId: "stale-response" }],
      });
    });

    await waitFor(() => expect(mockApi.get).toHaveBeenCalledTimes(3));
    expect(screen.queryByText("stale-response")).not.toBeInTheDocument();
    expect(
      screen.getByText("Loading Alertmanager silences...")
    ).toBeInTheDocument();

    act(() => {
      resolveCurrent({
        ...emptySilences,
        silences: [{ ...activeSilence, silenceId: "current-response" }],
      });
    });
    expect(await screen.findByText("current-response")).toBeInTheDocument();
    expect(
      screen.queryByText("Loading Alertmanager silences...")
    ).not.toBeInTheDocument();
  });

  it("allows a second create after success", async () => {
    mockApi.post.mockResolvedValue(activeSilence);
    const handleClose = renderModal();

    fillValidForm();
    fireEvent.click(screen.getByRole("button", { name: "Create silence" }));
    await waitFor(() => expect(handleClose).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(mockAlertsMutator).toHaveBeenCalledTimes(1));

    fillValidForm();
    fireEvent.click(screen.getByRole("button", { name: "Create silence" }));

    await waitFor(() => expect(mockApi.post).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(handleClose).toHaveBeenCalledTimes(2));
  });

  it("allows a second create after request failure", async () => {
    mockApi.post
      .mockRejectedValueOnce(new Error("create failed"))
      .mockResolvedValueOnce(activeSilence);
    const handleClose = renderModal();

    fillValidForm();
    fireEvent.click(screen.getByRole("button", { name: "Create silence" }));
    expect(await screen.findByText("create failed")).toBeInTheDocument();

    fillValidForm();
    fireEvent.click(screen.getByRole("button", { name: "Create silence" }));

    await waitFor(() => expect(mockApi.post).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(handleClose).toHaveBeenCalledTimes(1));
  });

  it("allows a second create after invalidation failure", async () => {
    mockApi.post.mockResolvedValue(activeSilence);
    mockAlertsMutator.mockRejectedValueOnce(new Error("SWR failed"));
    const handleClose = renderModal();

    fillValidForm();
    fireEvent.click(screen.getByRole("button", { name: "Create silence" }));
    await waitFor(() =>
      expect(toast.warning).toHaveBeenCalledWith(
        expect.stringContaining("could not be refreshed"),
        expect.anything()
      )
    );

    fillValidForm();
    fireEvent.click(screen.getByRole("button", { name: "Create silence" }));

    await waitFor(() => expect(mockApi.post).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(handleClose).toHaveBeenCalledTimes(2));
  });
});
