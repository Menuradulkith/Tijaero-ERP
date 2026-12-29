/**
 * Lookups shared by the HR pages, so lists and forms show names instead of ids and codes.
 */
import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";

import { employeeCoreApi, hrOrgApi } from "@/modules/hr/core-api";
import { fetchAllPages } from "@/utils/fetchAllPages";

/** Every employee the user may see, leavers included (old records still need their name). */
export function useEmployeeOptions() {
  return useQuery({
    queryKey: ["hr", "employees", "options"],
    queryFn: () => fetchAllPages((p) => employeeCoreApi.paged({ page: p + 1, size: 200, sort_by: "name" })),
    staleTime: 60_000,
    retry: false,
  });
}

/** Name of an employee by code ("EMP-0001") or by row id; falls back to the code / "Employee #id". */
export function useEmployeeNames() {
  const { data } = useEmployeeOptions();
  return useMemo(() => {
    const byCode = new Map((data ?? []).map((e) => [e.employee_id, e]));
    const byPk = new Map((data ?? []).map((e) => [e.id, e]));
    return {
      nameOf: (code: string) => byCode.get(code)?.full_name || code,
      nameOfPk: (pk: number) => byPk.get(pk)?.full_name || byPk.get(pk)?.employee_id || `Employee #${pk}`,
    };
  }, [data]);
}

/** "UNPAID" -> "No-pay leave" */
export function useLeaveTypeName() {
  const { data } = useQuery({ queryKey: ["hr", "leave-types", "names"], queryFn: () => hrOrgApi.leaveTypes.list(), staleTime: 300_000 });
  return useMemo(() => {
    const names = new Map((data ?? []).map((t) => [t.code.toLowerCase(), t.name]));
    return (code?: string | null) => (code ? names.get(code.toLowerCase()) ?? code.charAt(0).toUpperCase() + code.slice(1).toLowerCase() : "-");
  }, [data]);
}
