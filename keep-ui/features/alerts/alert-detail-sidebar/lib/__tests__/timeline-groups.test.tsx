import {
  assignGroup,
  areAllGroupsEnabled,
  DEFAULT_ENABLED_GROUPS,
  GROUPS,
  requestedActions,
  TRANSITION_ACTIONS,
} from "../timeline-groups";

const makeEvent = (action: string, extra: Record<string, unknown> = {}) => ({
  id: "event-1",
  user_id: "system",
  description: "",
  timestamp: "2026-01-01T00:00:00Z",
  fingerprint: "fp-1",
  action,
  ...extra,
});

describe("assignGroup", () => {
  it("puts triggered events with a firing or resolved status in transitions", () => {
    expect(
      assignGroup(makeEvent("alert was triggered", { status: "firing" }))
    ).toBe("transitions");
    expect(
      assignGroup(makeEvent("alert was triggered", { status: "resolved" }))
    ).toBe("transitions");
  });

  it("puts triggered events with any other status in status", () => {
    expect(
      assignGroup(makeEvent("alert was triggered", { status: "acknowledged" }))
    ).toBe("status");
    expect(
      assignGroup(makeEvent("alert was triggered", { status: null }))
    ).toBe("status");
    expect(assignGroup(makeEvent("alert was triggered"))).toBe("status");
  });

  it("splits manual and API status changes by the event status", () => {
    expect(
      assignGroup(
        makeEvent("alert status manually changed", { status: "firing" })
      )
    ).toBe("transitions");
    // A manual resolve can be stored as a status change with a
    // "... changed to resolved ..." description.
    expect(
      assignGroup(
        makeEvent("alert status manually changed", { status: "resolved" })
      )
    ).toBe("transitions");
    expect(
      assignGroup(
        makeEvent("alert status manually changed", { status: "acknowledged" })
      )
    ).toBe("status");
    expect(assignGroup(makeEvent("alert status manually changed"))).toBe(
      "status"
    );
    expect(
      assignGroup(
        makeEvent("alert status changed by API", { status: "firing" })
      )
    ).toBe("transitions");
    expect(
      assignGroup(
        makeEvent("alert status changed by API", { status: "resolved" })
      )
    ).toBe("transitions");
    expect(
      assignGroup(makeEvent("alert status changed by API", { status: null }))
    ).toBe("status");
  });

  it("puts every resolve action in transitions", () => {
    for (const action of [
      "alert automatically resolved",
      "alert automatically resolved by API",
      "alert manually resolved",
    ]) {
      expect(assignGroup(makeEvent(action))).toBe("transitions");
    }
  });

  it("puts acknowledge and undo in status", () => {
    expect(assignGroup(makeEvent("alert acknowledged"))).toBe("status");
    expect(assignGroup(makeEvent("alert status undone"))).toBe("status");
  });

  it("puts comment actions in comments", () => {
    for (const action of [
      "a comment was added to the alert",
      "a comment was removed from the alert",
      "a comment was edited",
    ]) {
      expect(assignGroup(makeEvent(action))).toBe("comments");
    }
  });

  it("splits enriched events between dedup and enrichment by description", () => {
    expect(
      assignGroup(
        makeEvent("alert enriched", {
          description:
            "Alert lastReceived enriched on deduplication from another alert",
        })
      )
    ).toBe("dedup");
    expect(
      assignGroup(makeEvent("alert enriched", { description: "some rule" }))
    ).toBe("enrichment");
    expect(assignGroup(makeEvent("alert enriched"))).toBe("enrichment");
  });

  it("puts the remaining enrichment actions in enrichment", () => {
    for (const action of [
      "alert un-enriched",
      "alert enriched by workflow",
      "alert enriched by mapping rule",
      "alert enriched by extraction rule",
      "alert enrichments disposed",
    ]) {
      expect(assignGroup(makeEvent(action))).toBe("enrichment");
    }
  });

  it("puts dedup events in dedup", () => {
    expect(assignGroup(makeEvent("alert was deduplicated"))).toBe("dedup");
  });

  it("puts everything else, including unknown actions, in service", () => {
    for (const action of [
      "alert was assigned with ticket",
      "alert was unassigned from ticket",
      "alert ticket was updated",
      "alert deleted",
      "Alert is in maintenance window",
      "Alert has been removed from maintenance window",
      "Alert dismissal expired",
      "some future action",
    ]) {
      expect(assignGroup(makeEvent(action))).toBe("service");
    }
  });
});

describe("requestedActions", () => {
  const ALL_KNOWN_ACTIONS = [
    "alert was triggered",
    "alert acknowledged",
    "alert automatically resolved",
    "alert automatically resolved by API",
    "alert manually resolved",
    "alert status manually changed",
    "alert status changed by API",
    "alert status undone",
    "alert enriched by workflow",
    "alert enriched by mapping rule",
    "alert enriched by extraction rule",
    "alert was deduplicated",
    "alert was assigned with ticket",
    "alert was unassigned from ticket",
    "alert ticket was updated",
    "alert enrichments disposed",
    "alert deleted",
    "alert enriched",
    "alert un-enriched",
    "a comment was added to the alert",
    "a comment was removed from the alert",
    "a comment was edited",
    "Alert is in maintenance window",
    "Alert has been removed from maintenance window",
    "Alert dismissal expired",
  ];

  const allGroups = Object.fromEntries(GROUPS.map((group) => [group.id, true]));

  it("requests only transition actions for the default groups", () => {
    expect(requestedActions(DEFAULT_ENABLED_GROUPS)).toEqual(
      TRANSITION_ACTIONS
    );
    expect(requestedActions(DEFAULT_ENABLED_GROUPS)).toHaveLength(6);
  });

  it("requests the shared actions once when transitions and status are both enabled", () => {
    const actions = requestedActions({ transitions: true, status: true });
    expect(actions).toContain("alert was triggered");
    expect(actions).toContain("alert status manually changed");
    expect(actions).toContain("alert status changed by API");
    expect(actions).toContain("alert acknowledged");
    expect(actions).toContain("alert status undone");
    // 6 transition + 5 status actions with 3 shared values.
    expect(actions).toHaveLength(8);
    expect(new Set(actions).size).toBe(actions.length);
  });

  it("requests the shared enrichment action when only dedup is enabled", () => {
    const actions = requestedActions({ dedup: true });
    expect(actions).toContain("alert was deduplicated");
    expect(actions).toContain("alert enriched");
    expect(actions).toHaveLength(2);
  });

  it("requests every known action exactly once when all groups are enabled", () => {
    const actions = requestedActions(allGroups);
    expect(actions).toHaveLength(ALL_KNOWN_ACTIONS.length);
    expect([...actions].sort()).toEqual([...ALL_KNOWN_ACTIONS].sort());
  });

  it("requests nothing when no group is enabled", () => {
    expect(requestedActions({})).toEqual([]);
    expect(areAllGroupsEnabled(DEFAULT_ENABLED_GROUPS)).toBe(false);
    expect(areAllGroupsEnabled(allGroups)).toBe(true);
  });
});
