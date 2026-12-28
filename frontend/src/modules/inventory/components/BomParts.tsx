/** UI pieces for the product BOM Structure tab. */
import { useState } from "react";
import { Box, Button, Collapse, Typography } from "@mui/material";
import AccountTreeOutlinedIcon from "@mui/icons-material/AccountTreeOutlined";
import ExpandLessIcon from "@mui/icons-material/ExpandLess";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import type { BomStep, BomSubStructure } from "../types";
import { flattenSteps, fmtQty } from "./bomTree";

const STATUS_LABEL = {
  draft: "Draft",
  pending: "Pending Approval",
  confirmed: "Approved",
  rejected: "Rejected",
} as const;

/** Read-only BOMs / materials of a sub-assembly, nested (multi-level). */
function SubSteps({ steps, depth }: { steps: BomStep[]; depth: number }) {
  if (!steps.length) {
    return (
      <Typography variant="body2" color="text.secondary">
        No BOMs.
      </Typography>
    );
  }
  return (
    <Box sx={{ display: "flex", flexDirection: "column", gap: 1 }}>
      {flattenSteps(steps).map(({ node: st, depth: level }) => (
        <Box key={st.id} sx={{ pl: level * 2 }}>
          <Typography variant="body2" fontWeight={600}>
            {st.name}
            {level > 0 ? ` × ${fmtQty(st.quantity)}` : ""}
            {st.work_area ? ` · ${st.work_area}` : ""}
            {st.minutes_per_unit != null ? ` · ${fmtQty(st.minutes_per_unit)} min/unit` : ""}
          </Typography>
          {st.materials.map((m) => (
            <Box key={m.id} sx={{ pl: 2 }}>
              <Typography variant="body2" color="text.secondary">
                {m.item_code} — {m.item_name} × {fmtQty(m.quantity)} {m.unit_of_measure || ""}
                {m.scrap_pct ? ` (+${fmtQty(m.scrap_pct)}% scrap)` : ""}
              </Typography>
              {m.sub_structure && <SubAssembly sub={m.sub_structure} depth={depth + 1} />}
            </Box>
          ))}
        </Box>
      ))}
    </Box>
  );
}

/** "Sub-assembly" toggle under a material that is another product with its own BOM Structure. */
export function SubAssembly({ sub, depth = 1 }: { sub: BomSubStructure; depth?: number }) {
  const [open, setOpen] = useState(false);
  const n = sub.steps.length;
  return (
    <Box sx={{ mt: 0.5 }}>
      <Button
        size="small"
        onClick={() => setOpen((o) => !o)}
        startIcon={<AccountTreeOutlinedIcon fontSize="small" />}
        endIcon={open ? <ExpandLessIcon /> : <ExpandMoreIcon />}
        sx={{ textTransform: "none" }}
      >
        Sub-assembly: {sub.product_code} — {sub.product_name} ({n} BOM
        {n === 1 ? "" : "s"}, {STATUS_LABEL[sub.status]})
      </Button>
      <Collapse in={open} unmountOnExit>
        <Box
          sx={{
            ml: 1.5,
            pl: 1.5,
            py: 1,
            borderLeft: 2,
            borderColor: "primary.light",
          }}
        >
          <SubSteps steps={sub.steps} depth={depth} />
        </Box>
      </Collapse>
    </Box>
  );
}
