import { AuditEvent } from "@/entities/alerts/model";

// Action values stored in the alert audit trail. The backend stores them as
// plain strings, there is no shared enum to import.
export const TRIGGERED_ACTION = "alert was triggered";
export const ACKNOWLEDGE_ACTION = "alert acknowledged";
export const STATUS_MANUALLY_CHANGED_ACTION = "alert status manually changed";
export const STATUS_CHANGED_BY_API_ACTION = "alert status changed by API";

// Every action that represents a firing <-> resolved transition. The two
// status-change actions also belong here because they can carry a firing or
// resolved status (the client splits them by the event status).
export const TRANSITION_ACTIONS = [
  TRIGGERED_ACTION,
  "alert automatically resolved",
  "alert automatically resolved by API",
  "alert manually resolved",
  STATUS_MANUALLY_CHANGED_ACTION,
  STATUS_CHANGED_BY_API_ACTION,
];

// Description prefix the backend writes when deduplication enriches
// lastReceived; such "alert enriched" rows are dedup events, not enrichment.
const DEDUP_DESCRIPTION_PREFIX = "Alert lastReceived enriched on deduplication";

export type TimelineGroupId =
  | "transitions"
  | "status"
  | "comments"
  | "enrichment"
  | "dedup"
  | "service";

export type TimelineGroup = {
  id: TimelineGroupId;
  label: string;
  actions: string[];
};

export type EnabledGroups = Record<string, boolean>;

export const GROUPS: TimelineGroup[] = [
  {
    id: "transitions",
    label: "Firing and resolved",
    actions: TRANSITION_ACTIONS,
  },
  {
    id: "status",
    label: "Other status changes",
    actions: [
      TRIGGERED_ACTION,
      ACKNOWLEDGE_ACTION,
      STATUS_MANUALLY_CHANGED_ACTION,
      STATUS_CHANGED_BY_API_ACTION,
      "alert status undone",
    ],
  },
  {
    id: "comments",
    label: "Comments",
    actions: [
      "a comment was added to the alert",
      "a comment was removed from the alert",
      "a comment was edited",
    ],
  },
  {
    id: "enrichment",
    label: "Enrichment",
    actions: [
      "alert enriched",
      "alert un-enriched",
      "alert enriched by workflow",
      "alert enriched by mapping rule",
      "alert enriched by extraction rule",
      "alert enrichments disposed",
    ],
  },
  {
    id: "dedup",
    label: "Deduplication",
    actions: ["alert was deduplicated", "alert enriched"],
  },
  {
    id: "service",
    label: "Service events",
    actions: [
      "alert was assigned with ticket",
      "alert was unassigned from ticket",
      "alert ticket was updated",
      "alert deleted",
      "Alert is in maintenance window",
      "Alert has been removed from maintenance window",
      "Alert dismissal expired",
    ],
  },
];

export const DEFAULT_ENABLED_GROUPS: EnabledGroups = {
  transitions: true,
  status: false,
  comments: false,
  enrichment: false,
  dedup: false,
  service: false,
};

type GroupableEvent = Pick<AuditEvent, "action" | "description"> & {
  status?: string | null;
};

export const assignGroup = (event: GroupableEvent): TimelineGroupId => {
  const { action, description, status } = event;

  if (action === TRIGGERED_ACTION) {
    return status === "firing" || status === "resolved"
      ? "transitions"
      : "status";
  }

  if (
    action === STATUS_MANUALLY_CHANGED_ACTION ||
    action === STATUS_CHANGED_BY_API_ACTION
  ) {
    // Old rows may hold a manual resolve as a status change whose
    // description says "... changed to resolved ...", so resolved counts
    // as a transition here too.
    return status === "firing" || status === "resolved"
      ? "transitions"
      : "status";
  }

  if (TRANSITION_ACTIONS.includes(action)) {
    return "transitions";
  }

  if (action === ACKNOWLEDGE_ACTION || action === "alert status undone") {
    return "status";
  }

  if (
    action === "a comment was added to the alert" ||
    action === "a comment was removed from the alert" ||
    action === "a comment was edited"
  ) {
    return "comments";
  }

  if (action === "alert enriched") {
    return description.startsWith(DEDUP_DESCRIPTION_PREFIX)
      ? "dedup"
      : "enrichment";
  }

  if (
    action === "alert un-enriched" ||
    action === "alert enriched by workflow" ||
    action === "alert enriched by mapping rule" ||
    action === "alert enriched by extraction rule" ||
    action === "alert enrichments disposed"
  ) {
    return "enrichment";
  }

  if (action === "alert was deduplicated") {
    return "dedup";
  }

  // Everything else (tickets, deleted, maintenance, dismissal) lands in
  // service events. The server only returns actions that are listed in
  // some group, so an action unknown to this file is never shown, even
  // when all groups are enabled. The contract test
  // timeline-groups-contract.test.tsx fails when the backend adds an
  // action that is not mapped here.
  return "service";
};

export const requestedActions = (enabledGroups: EnabledGroups): string[] => {
  const actions = new Set<string>();
  for (const group of GROUPS) {
    if (!enabledGroups[group.id]) {
      continue;
    }
    for (const action of group.actions) {
      actions.add(action);
    }
  }
  return Array.from(actions);
};

export const areAllGroupsEnabled = (enabledGroups: EnabledGroups): boolean =>
  GROUPS.every((group) => enabledGroups[group.id]);
