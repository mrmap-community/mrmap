import type { LiveRecord } from "./usePreview";

import { useEffect, useMemo, useState } from "react";
import { useTranslate } from "react-admin";
import { MapContainer, Rectangle, useMap } from "react-leaflet";

import { Box, Button, Stack, Typography } from "@mui/material";
import { CRS } from "leaflet";

import AutoResizeMapContainer from "../../../../MapContainer/ResizeAbleMapContainer";
import { extentBounds, validExtent } from "../../../../MapViewer/utils";

const FitSelection = ({ extent }: { extent?: number[] | null }) => {
  const map = useMap();
  // key the memo by the joined values, not the array identity: the extent
  // arrives as a fresh array with every preview render, and fitting the map
  // must only follow the values it carries, not the render which passed it
  const extentKey = extent?.join(",");
  const fitExtent = useMemo(
    () => (extentKey === undefined ? null : extentKey.split(",").map(Number)),
    [extentKey],
  );
  useEffect(() => {
    if (validExtent(fitExtent))
      map.fitBounds(extentBounds(fitExtent), { padding: [20, 20], maxZoom: 12 });
  }, [map, fitExtent]);
  return null;
};

/**
 * The map of the catalogue preview, drawing one rectangle per record which advertises a coverage.
 *
 * The live previews of layers and feature types are not drawn here: they run in the map viewer
 * stack, which asks the services themselves out of the capabilities document of the element.
 */
const PreviewMap = ({
  records,
  selectedRecord,
  onSelectRecord,
  extent,
}: {
  records?: LiveRecord[];
  selectedRecord?: number;
  onSelectRecord?: (index: number) => void;
  extent?: number[] | null;
}) => {
  const [expanded, setExpanded] = useState(false);
  const translate = useTranslate();
  return (
    <Stack spacing={1}>
      <Stack direction="row" spacing={1} sx={{ flexWrap: "wrap" }}>
        <Button
          onClick={() => setExpanded((value) => !value)}
          aria-pressed={expanded}
        >
          {translate(
            expanded ? "livePreview.collapseMap" : "livePreview.expandMap",
          )}
        </Button>
      </Stack>
      {!validExtent(extent) && (
        <Typography variant="body2">
          {translate("livePreview.noExtent")}
        </Typography>
      )}
      <Box
        sx={{
          height: expanded ? "75vh" : 380,
          position: "relative",
          width: "100%",
        }}
      >
        <MapContainer
          crs={CRS.EPSG4326}
          center={[30, 0]}
          zoom={2}
          keyboard
          scrollWheelZoom
          maxBounds={[
            [-85, -180],
            [85, 180],
          ]}
          style={{ height: "100%", width: "100%" }}
        >
          <AutoResizeMapContainer />
          <FitSelection extent={extent} />
          {records?.map(
            (record, index) =>
              validExtent(record.extent) && (
                <Rectangle
                  key={`${record.identifier}-${index}`}
                  bounds={extentBounds(record.extent)}
                  pathOptions={{
                    color: index === selectedRecord ? "#c14400" : "#1976d2",
                    weight: index === selectedRecord ? 4 : 1,
                  }}
                  eventHandlers={{ click: () => onSelectRecord?.(index) }}
                />
              ),
          )}
        </MapContainer>
      </Box>
      {records && (
        <Typography variant="caption">
          {translate("livePreview.coverage")}
        </Typography>
      )}
    </Stack>
  );
};

export default PreviewMap;
