import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type ReactElement,
  type SetStateAction,
} from "react";
import {
  useCreate,
  useDataProvider,
  useGetList,
  useNotify,
  useRefresh,
  useTranslate,
  type DataProvider,
  type RaRecord,
} from "react-admin";

import {
  Alert,
  Box,
  Button,
  Checkbox,
  Chip,
  CircularProgress,
  Divider,
  FormControlLabel,
  FormHelperText,
  Radio,
  RadioGroup,
  Stack,
  TextField,
  Typography,
} from "@mui/material";

import ContextBasedDialog from "../../Dialog/Dialog";
import DialogHeader from "../../Dialog/DialogHeader";
import {
  buildProposals,
  CRONTAB_PATTERN,
  DEFAULT_SCHEDULE,
  DEFAULT_TIMEOUT,
  DEFAULT_TYPE_NAMES,
  getSetupConfig,
  probeIdentity,
  type ProbeProposal,
} from "./monitoringSetupConfig";

export interface SetupMonitoringDialogProps {
  /** resource of the monitoring setting of the shown service */
  settingResource: string;
  /** id of the shown service; the dialog fetches nothing without it */
  serviceId?: string;
  onClose: () => void;
}

interface ApplyError {
  label: string;
  detail: string;
}

interface ApplySummary {
  created: number;
  skipped: number;
  settingCreated: boolean;
  errors: ApplyError[];
}

const errorDetail = (error: unknown): string =>
  error instanceof Error && error.message ? error.message : String(error);

/** records a failure once — identical rows would collide as list keys */
const pushError = (errors: ApplyError[], label: string, detail: string) => {
  if (
    !errors.some((error) => error.label === label && error.detail === detail)
  ) {
    errors.push({ label, detail });
  }
};

/** toggle a key in one of the two selection sets without mutating it */
const toggleKey = (
  setter: Dispatch<SetStateAction<Set<string>>>,
  key: string,
) => {
  setter((current) => {
    const next = new Set(current);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    return next;
  });
};

type CreateFn = ReturnType<typeof useCreate>[0];
type TranslateFn = ReturnType<typeof useTranslate>;

/** tags probes with the setting they were loaded for and their source resource */
const tagProbes = (
  probes: RaRecord[],
  settingId: string,
  resource: string,
): RaRecord[] =>
  probes.map((probe) => ({
    ...probe,
    __settingId: settingId,
    __resource: resource,
  }));

/** fetches the probes of one setting, tagged with setting and resource */
const fetchSettingProbes = (
  dataProvider: DataProvider,
  settingResource: string,
  settingId: string,
  resources: string[],
): Promise<RaRecord[]> =>
  Promise.all(
    resources.map((resource) =>
      dataProvider
        .getList(resource, {
          pagination: { page: 1, perPage: 100 },
          sort: { field: "id", order: "ASC" },
          filter: {},
          meta: {
            relatedResource: { resource: settingResource, id: settingId },
          },
        })
        .then(({ data }) => tagProbes(data, settingId, resource)),
    ),
  ).then((pages) => pages.flat());

/** the created probe keys recorded for one setting, created on demand */
const keySetOf = (
  keysBySetting: Map<string, Set<string>>,
  settingId: string,
): Set<string> => {
  let keys = keysBySetting.get(settingId);
  if (keys === undefined) {
    keys = new Set();
    keysBySetting.set(settingId, keys);
  }
  return keys;
};

interface SetupOptions {
  create: CreateFn;
  translate: TranslateFn;
  settingResource: string;
  serviceId?: string;
  target: string;
  /** setting created by an earlier partial apply, reused as the retry target */
  createdSettingId?: string;
  schedule: string;
  selectedProposals: ProbeProposal[];
  /** keys of probes which already exist under the selected target */
  existingKeys: Map<string, RaRecord>;
  /** keys of probes created locally, tracked per target setting */
  createdKeysFor: (settingId: string) => Set<string>;
}

interface SetupResult {
  created: number;
  skipped: number;
  settingCreated: boolean;
  /** id of the setting created in this run, persisted for a retry */
  newSettingId?: string;
  errors: ApplyError[];
}

/**
 * Creates the selected probes — and the new setting on demand — sequentially,
 * so that a probe which duplicates an already created one is skipped even
 * before the provider answers with the persisted records.
 */
const submitSetup = async (options: SetupOptions): Promise<SetupResult> => {
  const {
    create,
    translate,
    settingResource,
    serviceId,
    target,
    createdSettingId,
    schedule,
    selectedProposals,
    existingKeys,
    createdKeysFor,
  } = options;
  const errors: ApplyError[] = [];
  let created = 0;
  let skipped = 0;
  let settingCreated = false;
  let settingId: string | undefined;
  let newSettingId: string | undefined;

  if (target === "new") {
    if (createdSettingId !== undefined) {
      // the setting of an earlier partial apply is the retry target, so a
      // retry completes it instead of creating a second empty one
      settingId = createdSettingId;
    } else {
      try {
        const record = await create(
          settingResource,
          {
            data: {
              enabled: false,
              scheduleInterval: schedule.trim(),
              service: { id: serviceId },
            },
          },
          { returnPromise: true },
        );
        // the create hook resolves with the created record when asked to
        // return the promise; guard anyway to keep the contract explicit
        if (!record) {
          throw new Error("missing created record");
        }
        settingId = String(record.id);
        newSettingId = settingId;
        settingCreated = true;
        created += 1;
      } catch (error) {
        pushError(
          errors,
          translate("monitoringSetup.target.new"),
          errorDetail(error),
        );
      }
    }
  } else {
    settingId = target;
  }

  if (settingId !== undefined) {
    // duplicates are decided against the probes of this target only; the
    // same proposal under another setting is created, not skipped
    const createdKeys = createdKeysFor(settingId);
    const seen = new Set([...existingKeys.keys(), ...createdKeys]);
    for (const proposal of selectedProposals) {
      if (seen.has(proposal.dedupeKey)) {
        skipped += 1;
        continue;
      }
      try {
        await create(
          proposal.probeResource,
          { data: { ...proposal.data, setting: { id: settingId } } },
          { returnPromise: true },
        );
        seen.add(proposal.dedupeKey);
        createdKeys.add(proposal.dedupeKey);
        created += 1;
      } catch (error) {
        pushError(
          errors,
          translate(proposal.labelKey, proposal.labelOptions),
          errorDetail(error),
        );
      }
    }
  }
  return { created, skipped, settingCreated, newSettingId, errors };
};

/**
 * Guided setup of the monitoring of one service (#745): proposes the probes
 * which make sense for the protocol, lets the operator select and adjust them
 * and creates only the selected ones — opening, applying or cancelling never
 * runs a probe, and a new setting stays deactivated until it is activated in
 * its edit form.
 */
export const SetupMonitoringDialog = ({
  settingResource,
  serviceId,
  onClose,
}: SetupMonitoringDialogProps) => {
  const translate = useTranslate();
  const notify = useNotify();
  const refresh = useRefresh();
  const dataProvider = useDataProvider();
  const [create] = useCreate();
  const config = getSetupConfig(settingResource);

  const [target, setTarget] = useState<string>("new");
  const targetTouched = useRef(false);
  const [schedule, setSchedule] = useState(DEFAULT_SCHEDULE);
  const [timeoutValue, setTimeoutValue] = useState(DEFAULT_TIMEOUT);
  const [typeNames, setTypeNames] = useState(DEFAULT_TYPE_NAMES);
  const [deselected, setDeselected] = useState<Set<string>>(new Set());
  const [selectedExtras, setSelectedExtras] = useState<Set<string>>(new Set());
  const [applying, setApplying] = useState(false);
  const [summary, setSummary] = useState<ApplySummary>();
  const [createdSettingId, setCreatedSettingId] = useState<string>();
  const createdKeysBySetting = useRef<Map<string, Set<string>>>(new Map());
  // bumps after each apply so the per target keys pick up the new creations
  const [createdVersion, setCreatedVersion] = useState(0);

  const {
    data: settings = [],
    isPending: settingsPending,
    error: settingsError,
  } = useGetList(settingResource, {
    pagination: { page: 1, perPage: 100 },
    sort: { field: "id", order: "ASC" },
    filter: {},
    meta: { relatedResource: { resource: config?.serviceResource ?? settingResource, id: serviceId } },
  });

  // the first existing setting is the sensible target; only without any
  // setting, or after the operator decided otherwise, stays "new" selected
  const settingIds = settings.map((setting) => String(setting.id)).join(",");
  useEffect(() => {
    if (targetTouched.current || settingsPending) return;
    setTarget(settings.length > 0 ? String(settings[0].id) : "new");
    // the settings list is stable while the dialog is open
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settingsPending, settingIds]);

  const hasChildren = config?.childResource !== undefined;
  const { data: children = [] } = useGetList(config?.childResource ?? settingResource, {
    pagination: { page: 1, perPage: 100 },
    sort: { field: "id", order: "ASC" },
    filter: {},
    meta: { relatedResource: { resource: config?.serviceResource ?? settingResource, id: serviceId } },
  }, { enabled: hasChildren });

  // the probes of every setting of the service are loaded once; the visible
  // target selects which of them decide that a proposal is already configured
  const [existingProbes, setExistingProbes] = useState<RaRecord[]>([]);
  const [probesLoading, setProbesLoading] = useState(true);
  const [probesError, setProbesError] = useState<unknown>();
  const probeSources = useMemo(
    () =>
      config === undefined
        ? []
        : [config.capabilitiesProbe, config.operationProbe].map(
            (probe) => probe.resource,
          ),
    [config],
  );
  useEffect(() => {
    if (config === undefined || settingsPending) return;
    let cancelled = false;
    setProbesLoading(true);
    setProbesError(undefined);
    Promise.all(
      settings.map((setting) =>
        fetchSettingProbes(
          dataProvider,
          settingResource,
          String(setting.id),
          probeSources,
        ),
      ),
    )
      .then((pages) => {
        if (!cancelled) setExistingProbes(pages.flat());
      })
      .catch((error) => {
        if (!cancelled) setProbesError(error);
      })
      .finally(() => {
        if (!cancelled) setProbesLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // the settings list is stable while the dialog is open
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [config, settingsPending, settingIds, probeSources]);

  const proposals = useMemo(
    () =>
      config === undefined
        ? []
        : buildProposals(config, children, { timeout: timeoutValue, typeNames }),
    [config, children, timeoutValue, typeNames],
  );

  // duplicates are decided per selected target: probes stored under another
  // setting neither mark a proposal as configured nor are skipped on apply;
  // for an untouched "new" target nothing exists yet, so nothing is skipped
  const scopedSettingId = target === "new" ? createdSettingId : target;
  const existingKeys = useMemo(() => {
    const keys = new Map<string, RaRecord>();
    if (scopedSettingId === undefined) return keys;
    const localKeys = keySetOf(createdKeysBySetting.current, scopedSettingId);
    existingProbes.forEach((record) => {
      if (String(record.__settingId) !== scopedSettingId) return;
      const resource = String(record.__resource ?? "");
      const identity = probeIdentity(resource, record);
      if (localKeys.has(identity) || !keys.has(identity)) {
        keys.set(identity, { ...record, type: resource });
      }
    });
    localKeys.forEach((identity) => {
      if (!keys.has(identity)) keys.set(identity, { id: identity });
    });
    return keys;
    // createdVersion is the tick which asks for the recomputation after the
    // keys of the ref above changed; the ref itself never changes identity
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [existingProbes, scopedSettingId, createdVersion, createdKeysBySetting]);

  if (config === undefined) return null;

  const isChecked = (proposal: ProbeProposal): boolean =>
    proposal.optional ? selectedExtras.has(proposal.key) : !deselected.has(proposal.key);

  const toggle = (proposal: ProbeProposal) => {
    setSummary(undefined);
    if (proposal.optional) {
      toggleKey(setSelectedExtras, proposal.key);
    } else {
      toggleKey(setDeselected, proposal.key);
    }
  };

  const selectedProposals = proposals.filter(
    (proposal) => proposal.unavailableKey === undefined && isChecked(proposal),
  );
  const scheduleValid = CRONTAB_PATTERN.test(schedule.trim());
  const targetIsValid =
    target === "new"
      ? scheduleValid
      : settings.some((setting) => String(setting.id) === target);
  const canApply =
    !applying &&
    !probesLoading &&
    !probesError &&
    !settingsError &&
    targetIsValid &&
    selectedProposals.length > 0;

  const apply = async () => {
    setApplying(true);
    setSummary(undefined);
    try {
      const { created, skipped, settingCreated, newSettingId, errors } =
        await submitSetup({
          create,
          translate,
          settingResource,
          serviceId,
          target,
          createdSettingId,
          schedule,
          selectedProposals,
          existingKeys,
          createdKeysFor: (settingId) =>
            keySetOf(createdKeysBySetting.current, settingId),
        });
      // the created setting survives an unsuccessful apply: the retry
      // attaches the remaining probes to it instead of creating another one
      if (newSettingId !== undefined) setCreatedSettingId(newSettingId);
      if (created > 0) {
        refresh();
        setCreatedVersion((version) => version + 1);
      }
      if (errors.length === 0) {
        notify("monitoringSetup.notify.applied", { type: "success" });
        onClose();
      } else {
        setSummary({ created, skipped, settingCreated, errors });
      }
    } finally {
      setApplying(false);
    }
  };

  const renderProposal = (proposal: ProbeProposal) => {
    const configured =
      proposal.unavailableKey === undefined && existingKeys.has(proposal.dedupeKey);
    return (
      <FormControlLabel
        key={proposal.key}
        disabled={proposal.unavailableKey !== undefined || applying}
        control={
          <Checkbox
            checked={isChecked(proposal)}
            onChange={() => toggle(proposal)}
            slotProps={{
              input: {
                "aria-label": translate(proposal.labelKey, proposal.labelOptions),
              },
            }}
          />
        }
        label={
          <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
            <Typography component="span">
              {translate(proposal.labelKey, proposal.labelOptions)}
            </Typography>
            {proposal.unavailableKey !== undefined && (
              <Typography variant="body2" color="text.secondary" component="span">
                {translate(proposal.unavailableKey)}
              </Typography>
            )}
            {configured && (
              <Chip
                size="small"
                label={translate("monitoringSetup.proposals.alreadyConfigured")}
              />
            )}
          </Stack>
        }
      />
    );
  };

  const optionalProposals = proposals.filter((p) => p.optional);
  const mandatoryProposals = proposals.filter((p) => !p.optional);

  let settingsContent: ReactElement;
  if (settingsPending) {
    settingsContent = <CircularProgress size={20} />;
  } else if (settingsError) {
    settingsContent = (
      <Alert severity="error">
        {translate("monitoringSetup.error.load", {
          detail: errorDetail(settingsError),
        })}
      </Alert>
    );
  } else if (settings.length === 0) {
    settingsContent = (
      <Typography variant="body2" color="text.secondary">
        {translate("monitoringSetup.target.noneExisting")}
      </Typography>
    );
  } else {
    settingsContent = (
      <RadioGroup
        value={target}
        onChange={(event) => {
          targetTouched.current = true;
          setTarget(event.target.value);
          setSummary(undefined);
        }}
      >
        {settings.map((setting) => (
          <FormControlLabel
            key={String(setting.id)}
            value={String(setting.id)}
            disabled={applying}
            control={<Radio />}
            label={
              <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
                <Typography component="span">
                  {String(setting.scheduleInterval ?? "")}
                </Typography>
                <Chip
                  size="small"
                  label={translate(
                    setting.enabled
                      ? "monitoringSetup.target.enabled"
                      : "monitoringSetup.target.disabled",
                  )}
                  color={setting.enabled ? "success" : "default"}
                />
                <Typography variant="body2" color="text.secondary" component="span">
                  {translate("monitoringSetup.target.probes", {
                    smart_count: existingProbes.filter(
                      (probe) => probe.__settingId === String(setting.id),
                    ).length,
                  })}
                </Typography>
              </Stack>
            }
          />
        ))}
        <FormControlLabel
          value="new"
          disabled={applying}
          control={<Radio />}
          label={translate("monitoringSetup.target.new")}
        />
      </RadioGroup>
    );
  }

  let probesContent: ReactElement;
  if (probesError) {
    // without the answer on what already exists applying would
    // duplicate probes, so the dialog fails closed
    probesContent = (
      <Alert severity="error">
        {translate("monitoringSetup.error.load", {
          detail: errorDetail(probesError),
        })}
      </Alert>
    );
  } else if (probesLoading) {
    probesContent = <CircularProgress size={20} />;
  } else {
    probesContent = (
      <Stack spacing={0.5}>
        {mandatoryProposals.map(renderProposal)}
        {optionalProposals.length > 0 && (
          <>
            <Typography variant="body2" color="text.secondary" sx={{ pt: 1 }}>
              {translate("monitoringSetup.proposals.optionalHint")}
            </Typography>
            {optionalProposals.map(renderProposal)}
          </>
        )}
        {hasChildren && children.length === 0 && (
          <Typography variant="body2" color="text.secondary">
            {translate("monitoringSetup.proposals.emptyChildren")}
          </Typography>
        )}
      </Stack>
    );
  }

  return (
    <ContextBasedDialog
      open
      onClose={applying ? undefined : onClose}
      maxWidth="md"
      fullWidth
      contentDividers={false}
      title={
        <DialogHeader onClose={applying ? undefined : onClose}>
          {translate("monitoringSetup.title")}
        </DialogHeader>
      }
      actions={
        <>
          <Button onClick={onClose} disabled={applying}>
            {translate("ra.action.cancel")}
          </Button>
          <Button variant="contained" onClick={apply} disabled={!canApply}>
            {applying
              ? translate("monitoringSetup.applying")
              : translate("monitoringSetup.apply")}
          </Button>
        </>
      }
    >
      <Stack spacing={2} sx={{ py: 1 }}>
        <Typography variant="body2" color="text.secondary">
          {translate("monitoringSetup.description")}
        </Typography>

        <Box>
          <Typography variant="subtitle1">{translate("monitoringSetup.target.title")}</Typography>
          {settingsContent}
          {target === "new" && (
            <Box sx={{ pl: 4 }}>
              <TextField
                label={translate("monitoringSetup.target.schedule")}
                value={schedule}
                onChange={(event) => {
                  setSchedule(event.target.value);
                  setSummary(undefined);
                }}
                fullWidth
                margin="dense"
                disabled={applying}
                error={!scheduleValid}
                helperText={
                  scheduleValid
                    ? translate("monitoringSetup.target.scheduleHelper")
                    : translate("monitoringSetup.target.scheduleInvalid")
                }
              />
            </Box>
          )}
        </Box>

        <Divider />

        <Box>
          <Typography variant="subtitle1">
            {translate("monitoringSetup.proposals.title")}
          </Typography>
          {probesContent}

          <Stack direction="row" spacing={2} sx={{ pt: 2 }}>
            <TextField
              label={translate("monitoringSetup.proposals.timeout")}
              type="number"
              value={timeoutValue}
              onChange={(event) => {
                const next = Number(event.target.value);
                if (!Number.isNaN(next)) setTimeoutValue(next);
              }}
              disabled={applying}
              sx={{ width: 160 }}
              slotProps={{ htmlInput: { min: 1 } }}
            />
            {config.childResource === undefined && (
              <TextField
                label={translate("monitoringSetup.proposals.typeNames")}
                value={typeNames}
                onChange={(event) => {
                  setTypeNames(event.target.value);
                  setSummary(undefined);
                }}
                disabled={applying}
                sx={{ flexGrow: 1 }}
              />
            )}
          </Stack>
          {config.childResource === undefined && (
            <FormHelperText>
              {translate("monitoringSetup.proposals.typeNamesHelper")}
            </FormHelperText>
          )}
        </Box>

        {summary !== undefined && (
          <Alert
            severity={summary.errors.length > 0 ? "warning" : "success"}
          >
            <Stack spacing={0.5}>
              <Typography variant="body2">
                {translate("monitoringSetup.summary.created", {
                  smart_count: summary.created,
                })}
              </Typography>
              <Typography variant="body2">
                {translate("monitoringSetup.summary.skipped", {
                  smart_count: summary.skipped,
                })}
              </Typography>
              {summary.errors.map((error) => (
                <Typography
                  variant="body2"
                  key={`${error.label}|${error.detail}`}
                >
                  {translate("monitoringSetup.error.create", {
                    label: error.label,
                    detail: error.detail,
                  })}
                </Typography>
              ))}
            </Stack>
          </Alert>
        )}
      </Stack>
    </ContextBasedDialog>
  );
};

export default SetupMonitoringDialog;
