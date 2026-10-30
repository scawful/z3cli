import React from "react";
import { Text } from "ink";
import { useSettingsContext } from "../contexts/SettingsContext.js";
import { useCountdown } from "../hooks/useAnimatedFrame.js";

const URGENT_SECONDS = 10;

interface ApprovalCountdownProps {
  deadlineAt?: number;
  /** What the backend does when the time runs out, e.g. "auto-deny". */
  expiryAction: string;
}

export function ApprovalCountdown({ deadlineAt, expiryAction }: ApprovalCountdownProps): React.ReactElement | null {
  const { colors } = useSettingsContext();
  const secondsLeft = useCountdown(deadlineAt);
  if (secondsLeft === null) return null;
  const color = secondsLeft <= URGENT_SECONDS ? colors.error : colors.warning;
  return (
    <Text color={color}>{"  "}{expiryAction} in {secondsLeft}s</Text>
  );
}
