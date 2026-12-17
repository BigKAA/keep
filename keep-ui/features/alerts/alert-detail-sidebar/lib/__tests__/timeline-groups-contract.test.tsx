import * as fs from "fs";
import * as path from "path";

import { GROUPS, requestedActions } from "../timeline-groups";

// The backend enum keep/api/models/action_type.py is the source of truth
// for audit action values. It lives outside keep-ui, so resolve it
// relative to this test file: six levels up to the repository root.
const ACTION_TYPE_PATH = path.join(
  __dirname,
  "..",
  "..",
  "..",
  "..",
  "..",
  "..",
  "keep",
  "api",
  "models",
  "action_type.py"
);

// Matches enum member lines like `    TIGGERED = "alert was triggered"`.
const MEMBER_REGEX = /^\s+([A-Z][A-Z0-9_]*)\s*=\s*"([^"]*)"\s*$/gm;

const parseBackendActions = (): { name: string; value: string }[] => {
  const source = fs.readFileSync(ACTION_TYPE_PATH, "utf8");
  const members: { name: string; value: string }[] = [];
  let match: RegExpExecArray | null;
  while ((match = MEMBER_REGEX.exec(source)) !== null) {
    members.push({ name: match[1], value: match[2] });
  }
  return members;
};

// keep-ui can be tested on its own (for example in a container that mounts
// only this directory). Without the backend tree there is nothing to check
// against, so the contract is skipped instead of failing on a missing file.
const hasBackendEnum = fs.existsSync(ACTION_TYPE_PATH);
// The describe body runs even for a skipped suite, so it must not read the
// enum when the file is missing.
const describeContract = hasBackendEnum ? describe : describe.skip;

if (!hasBackendEnum) {
  console.warn(
    `timeline-groups contract test skipped: ${ACTION_TYPE_PATH} not found`
  );
}

describeContract("timeline groups vs the backend ActionType enum", () => {
  const backendActions = hasBackendEnum ? parseBackendActions() : [];

  // INCIDENT_* members are written with the incident id as the fingerprint
  // and never appear in the alert sidebar, so they are excluded here.
  const alertActionValues = backendActions
    .filter(({ name }) => !name.startsWith("INCIDENT_"))
    .map(({ value }) => value);

  const allGroups = Object.fromEntries(
    GROUPS.map((group) => [group.id, true])
  );

  it("parses the backend ActionType enum", () => {
    expect(backendActions.length).toBeGreaterThan(0);
    expect(alertActionValues).toContain("alert was triggered");
    expect(alertActionValues).toContain("alert was deduplicated");
  });

  it("maps every non-incident backend action to a timeline group", () => {
    const missing = alertActionValues.filter(
      (value) => !requestedActions(allGroups).includes(value)
    );
    if (missing.length > 0) {
      throw new Error(
        `Backend audit actions missing from the timeline groups: ${missing.join(
          ", "
        )}. Add them to a group in keep-ui/features/alerts/alert-detail-sidebar/lib/timeline-groups.ts, otherwise the sidebar can never request them.`
      );
    }
    expect(missing).toEqual([]);
  });

  it("requests exactly the non-incident backend actions when all groups are enabled", () => {
    expect(new Set(requestedActions(allGroups))).toEqual(
      new Set(alertActionValues)
    );
  });
});
