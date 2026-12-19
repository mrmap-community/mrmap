import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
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
 * Creates the new setting, reusing the one of an earlier partial apply as the
 * retry target, so a retry completes it instead of creating a second empty one.
 */
const createTargetSetting = async (options: {
  create: CreateFn;
  translate: TranslateFn;
  settingResource: string;
  serviceId?: string;
  schedule: string;
  createdSettingId?: string;
  errors: ApplyError[];
}): Promise<{ settingId?: string; newSettingId?: string; created: number }> => {
  const {
    create,
    translate,
    settingResource,
    serviceId,
    schedule,
    createdSettingId,
    errors,
  } = options;
  if (createdSettingId !== undefined) {
    return { settingId: createdSettingId, created: 0 };
  }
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
    const settingId = String(record.id);
    return { settingId, newSettingId: settingId, created: 1 };
  } catch (error) {
    pushError(
      errors,
      translate("monitoringSetup.target.new"),
      errorDetail(error),
    );
    return { created: 0 };
  }
};

/**
 * Creates the selected probes sequentially, so that a probe which duplicates
 * an already created one is skipped even before the provider answers with the
 * persisted records. Duplicates are decided against the probes of this target
 * only; the same proposal under another setting is created, not skipped.
 */
const createProbes = async (options: {
  create: CreateFn;
  translate: TranslateFn;
  settingId: string;
  proposals: ProbeProposal[];
  existingKeys: Map<string, RaRecord>;
  createdKeys: Set<string>;
  errors: ApplyError[];
}): Promise<{ created: number; skipped: number }> => {
  const { create, translate, settingId, proposals, existingKeys, createdKeys, errors } =
    options;
  const seen = new Set([...existingKeys.keys(), ...createdKeys]);
  let created = 0;
  let skipped = 0;
  for (const proposal of proposals) {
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
  return { created, skipped };
};

/**
 * Creates the selected probes — and the new setting on demand — sequentially.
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

  if (target !== "new") {
    settingId = target;
  } else {
    const setting = await createTargetSetting({
      create,
      translate,
      settingResource,
      serviceId,
      schedule,
      createdSettingId,
      errors,
    });
    settingId = setting.settingId;
    newSettingId = setting.newSettingId;
    settingCreated = newSettingId !== undefined;
    created += setting.created;
  }

  if (settingId !== undefined) {
    const probes = await createProbes({
      create,
      translate,
      settingId,
      proposals: selectedProposals,
      existingKeys,
      createdKeys: createdKeysFor(settingId),
      errors,
    });
    created += probes.created;
    skipped += probes.skipped;
  }
  return { created, skipped, settingCreated, newSettingId, errors };
};

const defaultTarget = (settings: RaRecord[]): string =>
  settings.length > 0 ? String(settings[0].id) : "new";

const isProposalChecked = (
  proposal: ProbeProposal,
  deselected: Set<string>,
  selectedExtras: Set<string>,
): boolean =>
  proposal.optional
    ? selectedExtras.has(proposal.key)
    : !deselected.has(proposal.key);

const toggleProposal = (
  proposal: ProbeProposal,
  setDeselected: Dispatch<SetStateAction<Set<string>>>,
  setSelectedExtras: Dispatch<SetStateAction<Set<string>>>,
) => {
  if (proposal.optional) {
    toggleKey(setSelectedExtras, proposal.key);
  } else {
    toggleKey(setDeselected, proposal.key);
  }
};

const isTargetValid = (
  target: string,
  settings: RaRecord[],
  scheduleValid: boolean,
): boolean =>
  target === "new"
    ? scheduleValid
    : settings.some((setting) => String(setting.id) === target);

const isApplyEnabled = (options: {
  applying: boolean;
  probesLoading: boolean;
  probesError: unknown;
  settingsError: unknown;
  targetValid: boolean;
  selectedCount: number;
}): boolean =>
  !options.applying &&
  !options.probesLoading &&
  !options.probesError &&
  !options.settingsError &&
  options.targetValid &&
  options.selectedCount > 0;

/** the keys of the probes which already exist under the selected target */
const collectExistingKeys = (
  existingProbes: RaRecord[],
  scopedSettingId: string | undefined,
  keysBySetting: Map<string, Set<string>>,
): Map<string, RaRecord> => {
  const keys = new Map<string, RaRecord>();
  if (scopedSettingId === undefined) return keys;
  const localKeys = keySetOf(keysBySetting, scopedSettingId);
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
};

/** loads the probes of all settings; the returned function cancels it */
const loadProbesInto = (options: {
  dataProvider: DataProvider;
  settingResource: string;
  settings: RaRecord[];
  probeSources: string[];
  onLoaded: (probes: RaRecord[]) => void;
  onFailed: (error: unknown) => void;
  onSettled: () => void;
}): (() => void) => {
  const {
    dataProvider,
    settingResource,
    settings,
    probeSources,
    onLoaded,
    onFailed,
    onSettled,
  } = options;
  let cancelled = false;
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
      if (!cancelled) onLoaded(pages.flat());
    })
    .catch((error) => {
      if (!cancelled) onFailed(error);
    })
    .finally(() => {
      if (!cancelled) onSettled();
    });
  return () => {
    cancelled = true;
  };
};

/** applies the outcome of one run: keep partial state or close on success */
const finishApply = (
  result: SetupResult,
  actions: {
    onSettingCreated: (settingId: string) => void;
    onCreated: () => void;
    onSummary: (summary: ApplySummary) => void;
    onApplied: () => void;
  },
) => {
  const { created, skipped, settingCreated, newSettingId, errors } = result;
  if (newSettingId !== undefined) actions.onSettingCreated(newSettingId);
  if (created > 0) actions.onCreated();
  if (errors.length === 0) actions.onApplied();
  else actions.onSummary({ created, skipped, settingCreated, errors });
};

interface TargetListProps {
  settings: RaRecord[];
  settingsPending: boolean;
  settingsError: unknown;
  target: string;
  applying: boolean;
  existingProbes: RaRecord[];
  translate: TranslateFn;
  onSelect: (value: string) => void;
}

const TargetList = ({
  settings,
  settingsPending,
  settingsError,
  target,
  applying,
  existingProbes,
  translate,
  onSelect,
}: TargetListProps) => {
  if (settingsPending) {
    return <CircularProgress size={20} />;
  }
  if (settingsError) {
    return (
      <Alert severity="error">
        {translate("monitoringSetup.error.load", {
          detail: errorDetail(settingsError),
        })}
      </Alert>
    );
  }
  if (settings.length === 0) {
    return (
      <Typography variant="body2" color="text.secondary">
        {translate("monitoringSetup.target.noneExisting")}
      </Typography>
    );
  }
  return (
    <RadioGroup value={target} onChange={(event) => onSelect(event.target.value)}>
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
};

interface ScheduleFieldProps {
  schedule: string;
  valid: boolean;
  applying: boolean;
  translate: TranslateFn;
  onChange: (value: string) => void;
}

const ScheduleField = ({
  schedule,
  valid,
  applying,
  translate,
  onChange,
}: ScheduleFieldProps) => (
  <Box sx={{ pl: 4 }}>
    <TextField
      label={translate("monitoringSetup.target.schedule")}
      value={schedule}
      onChange={(event) => onChange(event.target.value)}
      fullWidth
      margin="dense"
      disabled={applying}
      error={!valid}
      helperText={
        valid
          ? translate("monitoringSetup.target.scheduleHelper")
          : translate("monitoringSetup.target.scheduleInvalid")
      }
    />
  </Box>
);

interface ProbeRowProps {
  proposal: ProbeProposal;
  checked: boolean;
  disabled: boolean;
  configured: boolean;
  onToggle: () => void;
  translate: TranslateFn;
}

const ProbeRow = ({
  proposal,
  checked,
  disabled,
  configured,
  onToggle,
  translate,
}: ProbeRowProps) => (
  <FormControlLabel
    disabled={disabled}
    control={
      <Checkbox
        checked={checked}
        onChange={onToggle}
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

interface ProbeListProps {
  probesError: unknown;
  probesLoading: boolean;
  mandatory: ProbeProposal[];
  optional: ProbeProposal[];
  emptyChildren: boolean;
  existingKeys: Map<string, RaRecord>;
  isChecked: (proposal: ProbeProposal) => boolean;
  applying: boolean;
  onToggle: (proposal: ProbeProposal) => void;
  translate: TranslateFn;
}

const ProbeList = ({
  probesError,
  probesLoading,
  mandatory,
  optional,
  emptyChildren,
  existingKeys,
  isChecked,
  applying,
  onToggle,
  translate,
}: ProbeListProps) => {
  if (probesError) {
    // without the answer on what already exists applying would
    // duplicate probes, so the dialog fails closed
    return (
      <Alert severity="error">
        {translate("monitoringSetup.error.load", {
          detail: errorDetail(probesError),
        })}
      </Alert>
    );
  }
  if (probesLoading) {
    return <CircularProgress size={20} />;
  }
  const row = (proposal: ProbeProposal) => (
    <ProbeRow
      key={proposal.key}
      proposal={proposal}
      checked={isChecked(proposal)}
      disabled={proposal.unavailableKey !== undefined || applying}
      configured={
        proposal.unavailableKey === undefined &&
        existingKeys.has(proposal.dedupeKey)
      }
      onToggle={() => onToggle(proposal)}
      translate={translate}
    />
  );
  return (
    <Stack spacing={0.5}>
      {mandatory.map(row)}
      {optional.length > 0 && (
        <>
          <Typography variant="body2" color="text.secondary" sx={{ pt: 1 }}>
            {translate("monitoringSetup.proposals.optionalHint")}
          </Typography>
          {optional.map(row)}
        </>
      )}
      {emptyChildren && (
        <Typography variant="body2" color="text.secondary">
          {translate("monitoringSetup.proposals.emptyChildren")}
        </Typography>
      )}
    </Stack>
  );
};

interface ProposalOptionsFieldsProps {
  timeout: number;
  typeNames: string;
  applying: boolean;
  showTypeNames: boolean;
  translate: TranslateFn;
  onTimeoutChange: (value: number) => void;
  onTypeNamesChange: (value: string) => void;
}

const ProposalOptionsFields = ({
  timeout,
  typeNames,
  applying,
  showTypeNames,
  translate,
  onTimeoutChange,
  onTypeNamesChange,
}: ProposalOptionsFieldsProps) => (
  <>
    <Stack direction="row" spacing={2} sx={{ pt: 2 }}>
      <TextField
        label={translate("monitoringSetup.proposals.timeout")}
        type="number"
        value={timeout}
        onChange={(event) => {
          const next = Number(event.target.value);
          if (!Number.isNaN(next)) onTimeoutChange(next);
        }}
        disabled={applying}
        sx={{ width: 160 }}
        slotProps={{ htmlInput: { min: 1 } }}
      />
      {showTypeNames && (
        <TextField
          label={translate("monitoringSetup.proposals.typeNames")}
          value={typeNames}
          onChange={(event) => onTypeNamesChange(event.target.value)}
          disabled={applying}
          sx={{ flexGrow: 1 }}
        />
      )}
    </Stack>
    {showTypeNames && (
      <FormHelperText>
        {translate("monitoringSetup.proposals.typeNamesHelper")}
      </FormHelperText>
    )}
  </>
);

interface SummaryAlertProps {
  summary: ApplySummary;
  translate: TranslateFn;
}

const SummaryAlert = ({ summary, translate }: SummaryAlertProps) => (
  <Alert severity={summary.errors.length > 0 ? "warning" : "success"}>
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
        <Typography variant="body2" key={`${error.label}|${error.detail}`}>
          {translate("monitoringSetup.error.create", {
            label: error.label,
            detail: error.detail,
          })}
        </Typography>
      ))}
    </Stack>
  </Alert>
);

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
    setTarget(defaultTarget(settings));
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
    setProbesLoading(true);
    setProbesError(undefined);
    return loadProbesInto({
      dataProvider,
      settingResource,
      settings,
      probeSources,
      onLoaded: setExistingProbes,
      onFailed: setProbesError,
      onSettled: () => setProbesLoading(false),
    });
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
  const existingKeys = useMemo(
    () =>
      collectExistingKeys(
        existingProbes,
        scopedSettingId,
        createdKeysBySetting.current,
      ),
    // createdVersion is the tick which asks for the recomputation after the
    // keys of the ref above changed; the ref itself never changes identity
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [existingProbes, scopedSettingId, createdVersion, createdKeysBySetting],
  );

  if (config === undefined) return null;

  const isChecked = (proposal: ProbeProposal): boolean =>
    isProposalChecked(proposal, deselected, selectedExtras);

  const toggle = (proposal: ProbeProposal) => {
    setSummary(undefined);
    toggleProposal(proposal, setDeselected, setSelectedExtras);
  };

  const selectedProposals = proposals.filter(
    (proposal) => proposal.unavailableKey === undefined && isChecked(proposal),
  );
  const scheduleValid = CRONTAB_PATTERN.test(schedule.trim());
  const targetIsValid = isTargetValid(target, settings, scheduleValid);
  const canApply = isApplyEnabled({
    applying,
    probesLoading,
    probesError,
    settingsError,
    targetValid: targetIsValid,
    selectedCount: selectedProposals.length,
  });

  const apply = async () => {
    setApplying(true);
    setSummary(undefined);
    try {
      const result = await submitSetup({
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
      finishApply(result, {
        onSettingCreated: setCreatedSettingId,
        onCreated: () => {
          refresh();
          setCreatedVersion((version) => version + 1);
        },
        onApplied: () => {
          notify("monitoringSetup.notify.applied", { type: "success" });
          onClose();
        },
        onSummary: setSummary,
      });
    } finally {
      setApplying(false);
    }
  };

  const optionalProposals = proposals.filter((p) => p.optional);
  const mandatoryProposals = proposals.filter((p) => !p.optional);

  const selectTarget = (value: string) => {
    targetTouched.current = true;
    setTarget(value);
    setSummary(undefined);
  };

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
          <TargetList
            settings={settings}
            settingsPending={settingsPending}
            settingsError={settingsError}
            target={target}
            applying={applying}
            existingProbes={existingProbes}
            translate={translate}
            onSelect={selectTarget}
          />
          {target === "new" && (
            <ScheduleField
              schedule={schedule}
              valid={scheduleValid}
              applying={applying}
              translate={translate}
              onChange={(value) => {
                setSchedule(value);
                setSummary(undefined);
              }}
            />
          )}
        </Box>

        <Divider />

        <Box>
          <Typography variant="subtitle1">
            {translate("monitoringSetup.proposals.title")}
          </Typography>
          <ProbeList
            probesError={probesError}
            probesLoading={probesLoading}
            mandatory={mandatoryProposals}
            optional={optionalProposals}
            emptyChildren={hasChildren && children.length === 0}
            existingKeys={existingKeys}
            isChecked={isChecked}
            applying={applying}
            onToggle={toggle}
            translate={translate}
          />

          <ProposalOptionsFields
            timeout={timeoutValue}
            typeNames={typeNames}
            applying={applying}
            showTypeNames={config.childResource === undefined}
            translate={translate}
            onTimeoutChange={setTimeoutValue}
            onTypeNamesChange={(value) => {
              setTypeNames(value);
              setSummary(undefined);
            }}
          />
        </Box>

        {summary !== undefined && (
          <SummaryAlert summary={summary} translate={translate} />
        )}
      </Stack>
    </ContextBasedDialog>
  );
};

export default SetupMonitoringDialog;
