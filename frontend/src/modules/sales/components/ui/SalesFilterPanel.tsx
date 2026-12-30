import { ReactNode } from "react";
import {
  TFilterPanel,
  TStatusFilter,
  type TFilterStatusOption,
} from "@/components/tijaero";

interface SalesFilterPanelProps {
  statusOptions?: TFilterStatusOption[];
  statusValue?: string | null;
  onStatusChange?: (status: string | null) => void;
  children?: ReactNode;
}

export default function SalesFilterPanel({
  statusOptions,
  statusValue = null,
  onStatusChange,
  children,
}: SalesFilterPanelProps) {
  return (
    <TFilterPanel>
      {statusOptions && onStatusChange && (
        <TStatusFilter
          options={statusOptions}
          value={statusValue}
          onChange={onStatusChange}
        />
      )}
      {children}
    </TFilterPanel>
  );
}
