import React from 'react';
import { StatusChip, type StatusTone } from '@/components/ui';
import type { IssueStatus } from '@/types/models';
import { ISSUE_STATUS_LABELS } from '@/types/models';

const STATUS_TONE: Record<IssueStatus, StatusTone> = {
  open: 'attention',
  in_progress: 'info',
  resolved: 'success',
  wont_fix: 'off',
};

export interface IssueStatusChipProps {
  status: IssueStatus;
  prefix?: string;
}

export const IssueStatusChip: React.FC<IssueStatusChipProps> = ({ status, prefix }) => (
  <StatusChip tone={STATUS_TONE[status]}>
    {prefix ? `${prefix} (${ISSUE_STATUS_LABELS[status]})` : ISSUE_STATUS_LABELS[status]}
  </StatusChip>
);
