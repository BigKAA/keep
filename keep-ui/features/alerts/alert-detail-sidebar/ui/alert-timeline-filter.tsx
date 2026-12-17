import React from "react";
import {
  AdjustmentsHorizontalIcon,
  ArrowUturnLeftIcon,
  CheckIcon,
} from "@heroicons/react/24/outline";
import { DropdownMenu } from "@/shared/ui/DropdownMenu";
import { EnabledGroups, GROUPS } from "../lib/timeline-groups";

type AlertTimelineFilterProps = {
  groups: EnabledGroups;
  onChange: (groups: EnabledGroups) => void;
  onReset: () => void;
};

export const AlertTimelineFilter: React.FC<AlertTimelineFilterProps> = ({
  groups,
  onChange,
  onReset,
}) => {
  const handleToggle = (groupId: string) => {
    onChange({ ...groups, [groupId]: !groups[groupId] });
  };

  return (
    // DropdownMenu.Menu does not forward extra button props (title,
    // aria-label) to the trigger: a top-level menu merges its props
    // through the empty default parent.getItemProps, so only
    // icon/label/className survive. Until the shared component forwards
    // button props, the tooltip lives on the wrapper.
    <span title="Filter events">
      <DropdownMenu.Menu
        icon={AdjustmentsHorizontalIcon}
        label=""
        iconClassName="text-gray-500 group-hover:text-orange-500"
      >
        {GROUPS.map((group) => (
          <DropdownMenu.Item
            key={group.id}
            label={group.label}
            icon={groups[group.id] ? CheckIcon : undefined}
            onClick={() => handleToggle(group.id)}
          />
        ))}
        <DropdownMenu.Item
          label="Reset to default"
          icon={ArrowUturnLeftIcon}
          onClick={onReset}
        />
      </DropdownMenu.Menu>
    </span>
  );
};
