/**
 * TSubmitForApprovalButton - "Submit" on a draft document: asks once, then sends it to its approval page.
 *
 * Show it only while the document is a draft, and on pages with several tabs only on the first one. After
 * the first submit there is no button: saving an edit sends the document for approval again by itself.
 */
import { Button, Tooltip } from "@mui/material";
import SendIcon from "@mui/icons-material/Send";
import type { QueryKey } from "@tanstack/react-query";
import { TConfirmDialog, useConfirmDialog } from "../feedback-extended/TConfirmDialog";
import { useCrudMutation } from "../hooks/useCrudMutation";

interface Props<T> {
  /** What is submitted, e.g. "Purchase order PO-26000001". */
  name: string;
  submit: () => Promise<T>;
  onSubmitted?: (result: T) => void;
  invalidateQueryKeys?: QueryKey[];
  /** Why it cannot be submitted yet; shown as a tooltip on the disabled button. */
  blockedReason?: string;
  disabled?: boolean;
}

export function TSubmitForApprovalButton<T>({
  name,
  submit,
  onSubmitted,
  invalidateQueryKeys = [],
  blockedReason,
  disabled = false,
}: Props<T>) {
  const confirmDialog = useConfirmDialog();
  const mutation = useCrudMutation<T, void>({
    mutationFn: submit,
    invalidateQueryKeys: [...invalidateQueryKeys, ["approvals"]],
    successMessage: `${name} submitted for approval`,
    errorMessage: "Failed to submit for approval",
    onSuccess: (result) => onSubmitted?.(result),
  });
  const handleClick = async () => {
    const confirmed = await confirmDialog.confirm({
      title: "Submit for approval",
      message: `Submit ${name} for approval?`,
      confirmText: "Submit",
    });
    if (confirmed && !mutation.isPending) mutation.mutate();
  };
  return (
    <>
      <Tooltip title={blockedReason ?? "Send it for approval"}>
        <span>
          <Button
            size="small"
            variant="contained"
            startIcon={<SendIcon />}
            onClick={handleClick}
            disabled={disabled || !!blockedReason || mutation.isPending}
          >
            Submit
          </Button>
        </span>
      </Tooltip>
      <TConfirmDialog {...confirmDialog.dialogProps} />
    </>
  );
}

export default TSubmitForApprovalButton;
