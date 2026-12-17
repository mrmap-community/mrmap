import { useNotify, useTranslate } from "react-admin";

import ContentCopyIcon from "@mui/icons-material/ContentCopy";
import { IconButton, Tooltip } from "@mui/material";

/**
 * Copy one value to the clipboard and tell the user whether it worked.
 *
 * The clipboard of the browser answers a promise which rejects — mostly on a
 * page which is not focused — so a button which only calls it reports a success
 * the user never saw. The notification is the one rule for every value which is
 * offered for copying, in the header of a show screen as well as in the details
 * panel of a list.
 */
export function useCopyToClipboard() {
  const notify = useNotify();

  return async (value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      notify("recordShow.copied", { type: "info" });
    } catch {
      notify("recordShow.copyFailed", { type: "warning" });
    }
  };
}

interface CopyValueButtonProps {
  /** the value to put on the clipboard — nothing is offered for a value the api did not answer */
  readonly value?: string | null;
  /** translation key of the tooltip and the accessible name, e.g. `recordShow.copyId` */
  readonly tooltipKey: string;
}

/** The compact copy action of one value, for the panels which answer a record. */
export default function CopyValueButton({
  value,
  tooltipKey,
}: CopyValueButtonProps) {
  const translate = useTranslate();
  const copy = useCopyToClipboard();

  if (!value) return null;

  return (
    <Tooltip title={translate(tooltipKey)}>
      <IconButton
        size="small"
        aria-label={translate(tooltipKey)}
        onClick={() => void copy(value)}
      >
        <ContentCopyIcon fontSize="inherit" />
      </IconButton>
    </Tooltip>
  );
}
