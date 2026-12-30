/**
 * LocationsPage - the places stock is kept (main store, showroom, shelf...)
 *
 * Goods are received into a location and transfers move stock between them.
 */

import AddIcon from "@mui/icons-material/Add";
import DeleteIcon from "@mui/icons-material/Delete";
import { Box, Button, IconButton, TextField, Tooltip } from "@mui/material";
import type { GridRenderCellParams } from "@mui/x-data-grid";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState, type FormEvent } from "react";

import { usePermission } from "@/auth/permissions";
import {
  TEditButton,
  MasterDetailLayout,
  TConfirmDialog,
  TDataGrid,
  type TDataGridColumn,
  TFormDialog,
  TSearchBar,
  TSearchField,
  useCrudMutation,
  useTConfirmDialog,
} from "@/components/tijaero";
import { type Location, locationsApi } from "@/modules/common/api";
import { formatDateTimeReadable } from "@/utils/formatters";

const REFRESH = [["locations"], ["referenceData"]];

export default function LocationsPage() {
  const queryClient = useQueryClient();
  const confirmDialog = useTConfirmDialog();
  const canCreate = usePermission("common", "create");
  const canUpdate = usePermission("common", "update");
  const canDelete = usePermission("common", "delete");

  const [search, setSearch] = useState("");
  // null = closed, no id = a new location
  const [dialog, setDialog] = useState<{ id?: number; name: string } | null>(null);

  const { data: locations = [], isLoading, isError } = useQuery({
    queryKey: ["locations"],
    queryFn: () => locationsApi.getAll(),
  });

  const rows = useMemo(() => {
    const q = search.trim().toLowerCase();
    return q ? locations.filter((l) => l.name.toLowerCase().includes(q)) : locations;
  }, [locations, search]);

  const save = useCrudMutation({
    mutationFn: ({ id, name }: { id?: number; name: string }) =>
      id ? locationsApi.update(id, { name }) : locationsApi.create({ name }),
    invalidateQueryKeys: REFRESH,
    successMessage: "Location saved",
    errorMessage: "Failed to save the location",
    onSuccess: () => setDialog(null),
  });

  const remove = useCrudMutation({
    mutationFn: (id: number) => locationsApi.delete(id),
    invalidateQueryKeys: REFRESH,
    successMessage: "Location deleted",
    errorMessage: "Failed to delete the location",
  });

  const handleDelete = async (location: Location) => {
    const confirmed = await confirmDialog.confirm({
      title: "Delete Location",
      message: `Delete "${location.name}"? A location that has stock or documents cannot be deleted.`,
      confirmText: "Delete",
      confirmColor: "error",
    });
    if (confirmed) remove.mutate(location.id);
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const name = dialog?.name.trim();
    if (dialog && name && !save.isPending) save.mutate({ id: dialog.id, name });
  };

  const columns: TDataGridColumn<Location>[] = [
    { field: "name", header: "Location", flex: 1, minWidth: 240 },
    {
      field: "created_date",
      header: "Added On",
      width: 200,
      renderCell: (params: GridRenderCellParams<Location>) => formatDateTimeReadable(params.row.created_date) || "-",
    },
    ...(canUpdate || canDelete
      ? [
          {
            field: "actions",
            header: "",
            width: 100,
            sortable: false,
            align: "right" as const,
            renderCell: (params: GridRenderCellParams<Location>) => (
              <>
                {canUpdate && (
                  <TEditButton onClick={() => setDialog({ id: params.row.id, name: params.row.name })} />
                )}
                {canDelete && (
                  <Tooltip title="Delete">
                    <IconButton size="small" onClick={() => handleDelete(params.row)} disabled={remove.isPending}>
                      <DeleteIcon fontSize="small" />
                    </IconButton>
                  </Tooltip>
                )}
              </>
            ),
          },
        ]
      : []),
  ];

  return (
    <>
      <MasterDetailLayout
        title="Stock Locations"
        titleSlot={
          <TSearchBar canClear={!!search} onClear={() => setSearch("")}>
            <TSearchField label="Search locations" value={search} onChange={setSearch} />
          </TSearchBar>
        }
        onRefresh={() => queryClient.invalidateQueries({ queryKey: ["locations"] })}
        isLoading={isLoading}
        headerActions={
          canCreate ? (
            <Button variant="contained" size="small" startIcon={<AddIcon />} onClick={() => setDialog({ name: "" })} sx={{ mr: 1 }}>
              Add Location
            </Button>
          ) : undefined
        }
      >
        <Box sx={{ flex: 1, overflow: "hidden", display: "flex" }}>
          <TDataGrid<Location>
            rows={rows}
            columns={columns}
            loading={isLoading}
            pageSizeOptions={[10, 25, 50, 100]}
            pageSize={25}
            emptyMessage={isError ? "Could not load locations. Use refresh to try again." : "No locations found"}
            autoHeight={false}
            height="100%"
          />
        </Box>
      </MasterDetailLayout>

      <TFormDialog
        open={!!dialog}
        onClose={() => setDialog(null)}
        title={dialog?.id ? "Rename Location" : "New Location"}
        onSubmit={handleSubmit}
        isSubmitting={save.isPending}
        submitDisabled={!dialog?.name.trim()}
        submitText="Save"
        maxWidth="xs"
        columns={1}
      >
        <TextField
          autoFocus
          fullWidth
          required
          size="small"
          label="Location Name"
          value={dialog?.name ?? ""}
          onChange={(e) => setDialog((d) => d && { ...d, name: e.target.value })}
          inputProps={{ maxLength: 200 }}
        />
      </TFormDialog>
      <TConfirmDialog {...confirmDialog.dialogProps} />
    </>
  );
}
