/**
 * TEditButton - the Edit control used on every page: icon only, no text.
 *
 * Place it last in a right-aligned action group.
 */

import React from "react";
import EditIcon from "@mui/icons-material/Edit";
import { TIconButton, type TIconButtonProps } from "./TIconButton";

export type TEditButtonProps = Omit<TIconButtonProps, "children">;

export const TEditButton: React.FC<TEditButtonProps> = ({ tooltip = "Edit", ...rest }) => (
  <TIconButton color="primary" tooltip={tooltip} aria-label={tooltip} {...rest}>
    <EditIcon />
  </TIconButton>
);

export default TEditButton;
