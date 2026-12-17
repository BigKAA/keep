import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import { AlertSidebar } from "../alert-sidebar";
import { AlertMenu } from "@/features/alerts/alert-menu";
import { type AlertDto } from "@/entities/alerts/model";
import {
  DEFAULT_ENABLED_GROUPS,
  EnabledGroups,
  GROUPS,
} from "../../lib/timeline-groups";

// The real timeline component, rendered only by the filter integration
// tests; the default mock keeps the comments-wiring tests light.
const MockRealTimeline = jest.requireActual("../alert-timeline").AlertTimeline;
let mockRenderRealTimeline = false;
jest.mock("../alert-timeline", () => ({
  AlertTimeline: (props: any) =>
    mockRenderRealTimeline ? <MockRealTimeline {...props} /> : null,
}));

// Chrono pulls a heavy timeline widget; the tests only need the entries.
jest.mock("react-chrono", () => ({
  Chrono: ({ children }: { children: React.ReactNode }) => (
    <div data-testid="chrono-mock">{children}</div>
  ),
}));

// Pulls next/image and useProviders; the icon itself is irrelevant here.
jest.mock("@/components/ui/DynamicProviderIcon", () => ({
  DynamicImageProviderIcon: () => <div data-testid="provider-icon" />,
}));

const mockAuditData: any[] = [];
const mockUseAlertAudit = jest.fn(
  (_fingerprint: string, _options?: unknown, _query?: string) => ({
    data: mockAuditData,
    isLoading: false,
    mutate: jest.fn(),
  })
);
jest.mock("@/entities/alerts/model/useAlerts", () => ({
  useAlerts: () => ({ useAlertAudit: mockUseAlertAudit }),
}));

// Without a config the sidebar skips the timeline card entirely.
jest.mock("@/utils/hooks/useConfig", () => ({
  useConfig: () => ({ data: { ALERT_SIDEBAR_FIELDS: ["timeline"] } }),
}));

// The sidebar forwards the comments modal setter to AlertMenu; stub the menu
// itself and assert on the received props.
jest.mock("@/features/alerts/alert-menu", () => ({
  AlertMenu: jest.fn(() => null),
}));

jest.mock("@/utils/hooks/useProviders", () => ({
  useProviders: () => ({ data: { installed_providers: [] } }),
}));

// The sidebar fields lib pulls FormattedContent -> react-markdown, which
// ships ESM only.
jest.mock("@/shared/ui/FormattedContent/FormattedContent", () => ({
  FormattedContent: () => null,
}));

// Topology imports pull cytoscape; the sidebar only needs them as stubs.
jest.mock("@/app/(keep)/topology/ui/map", () => ({
  TopologyMap: () => null,
}));
jest.mock("@/app/(keep)/topology/TopologySearchContext", () => ({
  TopologySearchProvider: ({ children }: { children: React.ReactNode }) => (
    <>{children}</>
  ),
}));
jest.mock("../alert-sidebar-incidents", () => ({
  default: () => null,
}));

const alertFixture = {
  id: "alert-1",
  fingerprint: "fp-1",
  name: "CPU alert",
  source: ["prometheus"],
  lastReceived: new Date("2026-01-01T00:00:00Z"),
} as AlertDto;

const renderSidebar = () =>
  render(
    <AlertSidebar
      isOpen={true}
      toggle={() => {}}
      alert={alertFixture}
      setIsIncidentSelectorOpen={() => {}}
    />
  );

const setStoredGroups = (groups: EnabledGroups) =>
  window.localStorage.setItem("keephq-timeline-groups", JSON.stringify(groups));

const setAuditData = (events: any[]) => {
  mockAuditData.splice(0, mockAuditData.length, ...events);
};

const auditEvent = (
  id: string,
  action: string,
  extra: Record<string, unknown> = {}
) => ({
  id,
  user_id: "user",
  action,
  description: "",
  timestamp: "2026-01-02T00:00:00Z",
  fingerprint: "fp-1",
  ...extra,
});

const lastQuery = () =>
  new URLSearchParams(mockUseAlertAudit.mock.calls.at(-1)?.[2] ?? "");

const lastQueryActions = () => lastQuery().get("actions")?.split(",") ?? [];

describe("AlertSidebar comments wiring", () => {
  beforeEach(() => {
    window.localStorage.clear();
    mockUseAlertAudit.mockClear();
    mockRenderRealTimeline = false;
    setAuditData([]);
  });

  it("forwards setCommentsModalAlert to the sidebar action menu", () => {
    const setCommentsModalAlert = jest.fn();

    render(
      <AlertSidebar
        isOpen={true}
        toggle={() => {}}
        alert={alertFixture}
        setIsIncidentSelectorOpen={() => {}}
        setCommentsModalAlert={setCommentsModalAlert}
      />
    );

    const props = (AlertMenu as jest.Mock).mock.calls.at(-1)?.[0] ?? {};
    expect(props.isInSidebar).toBe(true);
    expect(props.setCommentsModalAlert).toBe(setCommentsModalAlert);
  });

  it("omits the comments setter when it is not provided", () => {
    render(
      <AlertSidebar
        isOpen={true}
        toggle={() => {}}
        alert={alertFixture}
        setIsIncidentSelectorOpen={() => {}}
      />
    );

    const props = (AlertMenu as jest.Mock).mock.calls.at(-1)?.[0] ?? {};
    expect(props.setCommentsModalAlert).toBeUndefined();
  });
});

describe("AlertSidebar timeline filter", () => {
  beforeEach(() => {
    window.localStorage.clear();
    mockUseAlertAudit.mockClear();
    mockRenderRealTimeline = true;
    setAuditData([]);
  });

  it("requests the audit with the enabled groups' actions and limit 500", () => {
    renderSidebar();

    expect(mockUseAlertAudit).toHaveBeenLastCalledWith(
      "fp-1",
      { revalidateOnFocus: false },
      expect.any(String)
    );
    expect(lastQuery().get("limit")).toBe("500");
    const actions = lastQueryActions();
    expect(actions).toContain("alert was triggered");
    expect(actions).not.toContain("alert acknowledged");
  });

  it("respects groups stored in localStorage and filters the rows", () => {
    setStoredGroups({
      ...DEFAULT_ENABLED_GROUPS,
      transitions: false,
      comments: true,
    });
    setAuditData([
      auditEvent("1", "alert was triggered", { status: "firing" }),
      auditEvent("2", "a comment was added to the alert"),
    ]);

    renderSidebar();

    expect(
      screen.getByText("a comment was added to the alert")
    ).toBeInTheDocument();
    expect(screen.queryByText("alert was triggered")).not.toBeInTheDocument();
    const actions = lastQueryActions();
    expect(actions).toContain("a comment was added to the alert");
    expect(actions).not.toContain("alert was triggered");
  });

  it("shows the empty state with a shortcut for an empty response with a partial filter", () => {
    renderSidebar();

    expect(
      screen.getByText("No events in the selected groups")
    ).toBeInTheDocument();

    fireEvent.click(screen.getByText("Show all groups"));

    // Every group is enabled now, so their actions are requested.
    const actions = lastQueryActions();
    expect(actions).toContain("alert acknowledged");
    expect(actions).toContain("a comment was added to the alert");
    expect(actions).toHaveLength(
      new Set(GROUPS.flatMap((group) => group.actions)).size
    );
  });

  it("keeps the synthetic entry for an empty response with all groups enabled", () => {
    setStoredGroups(Object.fromEntries(GROUPS.map((g) => [g.id, true])));

    renderSidebar();

    expect(screen.getByText("alert is triggered")).toBeInTheDocument();
    expect(
      screen.queryByText("No events in the selected groups")
    ).not.toBeInTheDocument();
  });

  it("changes the query when a group is toggled in the filter menu", () => {
    renderSidebar();

    const actionsBefore = lastQueryActions();
    expect(actionsBefore).not.toContain("a comment was added to the alert");

    // The filter is a Headless UI MenuButton toggling on click.
    fireEvent.click(screen.getByRole("button", { name: "Filter events" }));
    fireEvent.click(screen.getByText("Comments"));

    const actions = lastQueryActions();
    // Enabling a group requests its whole action list.
    expect(actions).toContain("a comment was added to the alert");
    expect(actions).toContain("a comment was removed from the alert");
    expect(actions).toContain("a comment was edited");
    expect(actions).not.toContain("alert acknowledged");
    expect(lastQuery().get("limit")).toBe("500");
  });
});
