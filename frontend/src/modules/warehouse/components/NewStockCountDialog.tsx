/**
 * "New Stock Count" dialog: optional location and item category,
 * remark. On success the caller opens the new count's sheet.
 */
import { handleApiError } from "@/components/tijaero";
import { useReferenceData } from "@/hooks";
import { materialCategoriesApi } from "@/modules/materials/api";
import {
  Alert,
  Autocomplete,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { stockCountApi, type StockCount } from "../stockCountApi";

interface Props {
  open: boolean;
  onClose: () => void;
  onCreated: (count: StockCount) => void;
}

export default function NewStockCountDialog({ open, onClose, onCreated }: Props) {
  const { data: refData, isLoading: isLoadingRef } = useReferenceData(["locations"]);
  const locations = refData?.locations || [];

  const { data: categories = [], isLoading: isLoadingCategories } = useQuery({
    queryKey: ["materialCategories", "active"],
    queryFn: () => materialCategoriesApi.getAll(0, 100000, true),
    staleTime: 5 * 60 * 1000,
    enabled: open,
  });

  const [locationId, setLocationId] = useState<number | null>(null);
  const [categoryId, setCategoryId] = useState<number | null>(null);
  const [remark, setRemark] = useState("");
  const [error, setError] = useState("");

  // Fresh form each time the dialog opens.
  useEffect(() => {
    if (!open) return;
    setLocationId(null);
    setCategoryId(null);
    setRemark("");
    setError("");
  }, [open]);

  const createMutation = useMutation({
    mutationFn: () =>
      stockCountApi.create({
        location_id: locationId,
        category_id: categoryId,
        remark: remark.trim() || null,
      }),
    onSuccess: (count) => onCreated(count),
    onError: (e) => setError(handleApiError(e, "Could not create the stock count")),
  });

  const submit = () => {
    if (createMutation.isPending) return;
    setError("");
    createMutation.mutate();
  };

  return (
    <Dialog open={open} onClose={createMutation.isPending ? undefined : onClose} maxWidth="sm" fullWidth>
      <DialogTitle>New Stock Count</DialogTitle>
      <DialogContent dividers>
        <Stack spacing={2}>
          <Typography variant="body2" color="text.secondary">
            The count sheet lists every item on hand (or only the chosen location / category) with its system
            quantity. Enter what you count, then post the count to adjust stock.
          </Typography>
          <Autocomplete
            size="small"
            options={locations}
            getOptionLabel={(o) => o.name || ""}
            value={locations.find((l) => l.id === locationId) || null}
            onChange={(_, v) => setLocationId(v ? v.id : null)}
            renderInput={(params) => (
              <TextField {...params} label="Location" placeholder="All locations" InputLabelProps={{ ...params.InputLabelProps, shrink: true }} />
            )}
            noOptionsText={isLoadingRef ? "Loading..." : "No locations found"}
          />
          <Autocomplete
            size="small"
            options={categories}
            getOptionLabel={(o) => o.name || ""}
            value={categories.find((c) => c.id === categoryId) || null}
            onChange={(_, v) => setCategoryId(v ? v.id : null)}
            renderInput={(params) => (
              <TextField {...params} label="Item category" placeholder="All categories" InputLabelProps={{ ...params.InputLabelProps, shrink: true }} />
            )}
            noOptionsText={isLoadingCategories ? "Loading..." : "No categories found"}
          />
          <TextField
            size="small"
            label="Remark"
            value={remark}
            onChange={(e) => setRemark(e.target.value)}
            multiline
            minRows={2}
            inputProps={{ maxLength: 500 }}
          />
          {error && <Alert severity="error">{error}</Alert>}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={createMutation.isPending}>
          Cancel
        </Button>
        <Button variant="contained" onClick={submit} disabled={createMutation.isPending}>
          {createMutation.isPending ? "Creating..." : "Create"}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
