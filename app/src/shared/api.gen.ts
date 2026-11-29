// GENERATED: do not edit by hand.
// `uv run lockwire api-types --out app/src/shared/api.gen.ts` regenerates this
// file from `src/lockwire/api_payload.py`. CI regenerates and diffs on every run;
// a stale committed file fails the build (packaging/generate-types.md).


export interface AcceptedRow {
  title: string;
  observed: string;
  reason: string;
  witness: string;
  date: string;
}

export interface AddPartNumber {
  key: string;
  value: number;
  unit: string;
  kind: "datasheet" | "source_file" | "assumed";
  source: string;
}

export interface AddPartOption {
  id: string;
  name: string;
  numbers: (AddPartNumber)[];
  fits: (string)[];
  frames?: (string)[];
}

export interface AddPartPayload {
  rails: (string)[];
  parts: (AddPartOption)[];
  stock?: (StockOption)[];
  kit?: (KitOption)[];
}

export interface AddsUpRow {
  name: string;
  text: string;
  margin: string;
  raw: string;
  mark: string | null;
}

export interface Alternative {
  text: string;
  value: number;
  unit: string;
  kind: string;
  mark?: string | null;
  rail?: string | null;
  device?: string | null;
}

export interface AssertionOutcome {
  path: string;
  status: "PASS" | "FAIL" | "UNSCORED" | "ERROR";
}

export type BlamePayload = (BlameRow)[];

export interface BlameRow {
  path: string;
  value: Record<string, unknown>;
  source: string;
  witness: string;
  locked_at: string;
  compared_from?: string | null;
  last_changing_commit?: string | null;
}

export interface BudgetRow {
  id: string;
  kind: string;
  value: number | null;
  limit: number;
  unit: string;
  direction: string;
  state: string;
  note: string | null;
  source: string | null;
  witness: string | null;
  locked_at: string | null;
  limit_raised: string | null;
}

export interface Card {
  severity: "violation" | "warning" | "not_scored";
  tag: string;
  title: string;
  body: string;
  fix: string;
  raw: string;
  hits: (string)[];
  faults: (string)[];
  affected: (string)[];
  targets: (Target)[];
  whole?: boolean;
  count: number;
  count_figure: Figure;
  observed: Figure | null;
  expected: Figure | null;
  alternatives: (Alternative)[];
  figure_note: string | null;
  shape: string;
  label: string;
  group_title: string;
  instead: (Instead)[];
  also_in_run: boolean;
  consumer?: (string)[] | null;
  quantity?: string | null;
  owner?: string | null;
  cluster_root?: string | null;
  involves?: (string)[];
  next_command?: string | null;
}

export interface CardPin {
  number: string;
  name?: string | null;
  functions?: (string)[];
  aliases?: (string)[];
  capabilities?: (string)[];
  os_device?: string | null;
}

export interface CheckFinding {
  severity: "violation" | "warning" | "not_scored";
  quantity: string;
  observed: string;
  expected: string;
  observed_quantity?: Quantity | null;
  expected_quantity?: Quantity | null;
  delta?: string | null;
  dependent?: string | null;
  owner?: string | null;
  source?: string | null;
  witness?: string | null;
  locked_at?: string | null;
  action: string;
  next_command?: string | null;
  next_tool?: string | null;
  cluster_root?: string | null;
  cluster_members?: (string)[];
  stage?: number | null;
  alternatives?: (Alternative)[];
  advice_unsourced?: boolean;
  unsolved_poses?: (UnsolvedPose)[];
  observed_shown?: string | null;
}

export interface CheckPayload {
  format_version: string;
  schema_version: string;
  cli_line?: string | null;
  robot: string;
  verdict: "REFUSED" | "NO-GO" | "GO_WITH_NOTES" | "GO" | "NOT_SCORED";
  exit_code: number;
  counts: Counts;
  scored: number | null;
  findings: (CheckFinding)[];
  accepted?: (Finding)[] | null;
  accepted_unmatched?: (UnmatchedAccepted)[] | null;
  not_compared?: (NotCompared)[];
  artifact_type: "lockwire-check-report";
  scene?: ScenePayload | SceneUnchanged | null;
  scene_note?: string | null;
  headline: string;
  graph?: Graph | null;
  forces: ForceDocument;
  revision?: string | null;
  missing_inputs?: MissingInputs | null;
  notes?: (string)[];
}

export interface CollisionPairRow {
  link1: string;
  link2: string;
  reason: string;
}

export interface Constraint {
  id: string;
  label: string;
  domain: "mechanical" | "electrical" | "data" | "thermal" | "health";
  used: number | null;
  limit: number | null;
  unit: string;
  margin_pct: number | null;
  status: "ok" | "warn" | "bad" | "unset";
  used_kind: "declared" | "measured" | "derived" | "catalog" | "projected" | null;
  limit_kind: "declared" | "measured" | "derived" | "catalog" | "projected" | null;
  parts: (string)[];
  components: (string)[];
}

export interface ControlsFact {
  label: string;
  value: number;
  unit: string;
}

export interface ControlsJoint {
  joint: string;
  label: string;
  facts: (ControlsFact)[];
  t_s: (number)[];
  position: (number)[];
  advice: (string)[];
}

export interface ControlsMotor {
  id: string;
  label: string;
  facts: (ControlsFact)[];
  torque_nm: (number)[];
  speed_rad_s: (number)[];
  efficiency_pct: (number)[];
  advice: (string)[];
}

export interface Counts {
  violation: number;
  warning: number;
  not_scored: number;
  advice?: number;
}

export interface DeclareFace {
  title: string;
  lines: (string)[];
}

export interface DeclareFormPayload {
  rows: (DeclareRow)[];
  witness: DeclareWitnessBox;
  revision?: string | null;
  add_part?: AddPartPayload;
}

export interface DeclareRow {
  path: string;
  label: string;
  group: string;
  short: string;
  unit: string | null;
  kind: "declared" | "measured" | "derived" | "catalog" | "projected";
  value: number | (number)[] | null;
  provenance: Provenance | null;
  part?: string | null;
}

export interface DeclareWitnessBox {
  prefill: string;
}

export interface DescribePayload {
  format_version: string;
  schema_version: string;
  cli_line?: string | null;
  artifact_type: "lockwire-describe";
  robot: string;
  files: Record<string, string>;
}

export interface DesignFace {
  title: string;
  parts: (DesignFacePart)[];
  cli: string;
}

export interface DesignFacePart {
  id: string;
  rail: string;
  draw: Figure | null;
}

export interface DiffPayload {
  changed: boolean;
  changes: (FieldChangeRow)[];
  added: (EntityChangeRow)[];
  removed: (EntityChangeRow)[];
  findings_new: (FindingRefRow)[];
  findings_gone: (FindingRefRow)[];
}

export interface EditPayload {
  format_version: string;
  schema_version: string;
  cli_line?: string | null;
  artifact_type: "lockwire-edit-result";
  contract_sha: string | null;
  revision?: string | null;
  contract_sha_error?: string | null;
  written: boolean;
  diff: string;
  lines: (string)[];
}

export interface EntityChangeRow {
  kind: string;
  id: string;
}

export interface Faces {
  design: DesignFace;
  declare: DeclareFace;
  plan: PlanFace;
  reference: ReferenceFace;
}

export interface FieldChangeRow {
  path: string;
  old: unknown;
  new: unknown;
  witness: string | null;
  source: string | null;
  limit_raised: boolean;
}

export interface Figure {
  value: number;
  unit: string;
  kind: "declared" | "measured" | "derived" | "catalog" | "projected";
  by: string;
  mark?: string | null;
}

export interface Finding {
  severity: "violation" | "warning" | "not_scored";
  quantity: string;
  observed: string;
  expected: string;
  observed_quantity?: Quantity | null;
  expected_quantity?: Quantity | null;
  delta?: string | null;
  dependent?: string | null;
  owner?: string | null;
  source?: string | null;
  witness?: string | null;
  locked_at?: string | null;
  action: string;
  next_command?: string | null;
  next_tool?: string | null;
  cluster_root?: string | null;
  cluster_members?: (string)[];
  stage?: number | null;
  alternatives?: (Alternative)[];
  advice_unsourced?: boolean;
  unsolved_poses?: (UnsolvedPose)[];
}

export interface FindingLabel {
  label: string;
  targets: (Target)[];
  whole?: boolean;
  instead?: (Instead)[];
  fix?: string;
}

export interface FindingRefRow {
  severity: string;
  quantity: string;
}

export interface ForceDocument {
  gravity: ForceFigure;
  mass_total: ForceFigure;
  cg: ForceFigure;
  inertia?: ForceFigure | null;
  masses: (ForceFigure)[];
  mounts: (ForceFigure)[];
  mount_shapes: (ForceMountShape)[];
  not_scored: (ForceFigure)[];
  joint_torques?: (JointTorqueRow)[];
  standing?: (StandingRow)[];
  stance?: StanceRecord | null;
}

export interface ForceFigure {
  value: number | (number)[] | null;
  unit: string;
  kind: string;
  not_scored_because?: string | null;
  id?: string | null;
  quantity?: string | null;
  complete?: boolean | null;
  limitation?: string | null;
  frame?: string | null;
  note?: string | null;
  reaction_n?: number | null;
  moment_nm?: number | null;
  span_axis?: string | null;
  mass_kind?: string | null;
  material?: string | null;
  mass_note?: string | null;
}

export interface ForceMountShape {
  id: string;
  kind: "plate" | "bracket" | "tube" | "custom-mesh";
  dimensions: ForceFigure;
  fastener_pattern: string | null;
  mesh_path: string | null;
}

export interface Graph {
  off: GraphLens;
  mechanical: GraphLens;
  power: GraphLens;
  data: GraphLens;
  health: GraphLens;
}

export interface GraphEdge {
  from: string;
  to: string;
  label: string;
}

export interface GraphLens {
  nodes: (GraphNode)[];
  edges: (GraphEdge)[];
  label: string;
  caption: string;
}

export interface GraphNode {
  id: string;
  label: string;
  sub: string;
  kind: "link" | "device" | "rail" | "source" | "host" | "bus";
  value?: number | null;
  limit?: number | null;
  nominal_v?: number | null;
  sweep?: (RailSweepPoint)[] | null;
}

export interface Instead {
  text: string;
  kind: string;
  rail?: string | null;
  device?: string | null;
}

export interface JointHeadroom {
  needed_nm: number;
  available_nm: number;
  ratio: number;
}

export interface JointTorqueRow {
  joint: string;
  peak: number;
  unit: string;
  limit: number;
  headroom: number;
  pose_deg: Record<string, number>;
  passed: boolean;
  loop?: LoopTorque | null;
}

export interface KitOption {
  id: string;
  name: string;
  outline_only: boolean;
}

export interface LinkSolid {
  kind: "box" | "cylinder" | "sphere";
  size?: (number)[] | null;
  radius?: number | null;
  length?: number | null;
  position: (number)[];
  rotation: (number)[];
}

export interface LogEntry {
  sha: string;
  author: string;
  date: string;
  message: string;
  verdict: "REFUSED" | "NO-GO" | "GO_WITH_NOTES" | "GO" | "NOT_SCORED";
  fact_diff: DiffPayload | null;
}

export type LogPayload = (LogEntry)[];

export interface LoopTorque {
  lowest: number;
  lowest_pose_deg: Record<string, number>;
  at_file_pose: number | null;
  solved: number;
  total: number;
  refined: "yes" | "no" | "capped";
  unsolved_poses: (UnsolvedPose)[];
}

export interface MaterialCompare {
  link: string;
  rows: (MaterialCompareRow)[];
  note?: string | null;
}

export interface MaterialCompareRow {
  material: string;
  density_kg_m3: number;
  link_mass_kg: number;
  total_mass_kg: number;
  worst_margin_nm?: number | null;
  worst_joint?: string | null;
  delta_mass_kg?: number | null;
  delta_margin_nm?: number | null;
  current: boolean;
  printed: boolean;
}

export interface MaterialOption {
  name: string;
  density_kg_m3: number;
  source: string;
  source_label: string;
  source_url?: string | null;
  caveat?: string | null;
}

export interface MeshGap {
  missing: number;
  total: number;
  example: string;
}

export interface MissingInput {
  key: string;
  name: string;
  covers: string;
  unlocks: string;
  how: string;
  lines: (string)[];
}

export interface MissingInputs {
  items: (MissingInput)[];
  not_declared?: NotDeclared | null;
}

export interface MotionJoint {
  name: string;
  velocity: (number)[];
  acceleration: (number)[];
  torque: (number)[];
  velocity_limit?: number | null;
  acceleration_limit?: number | null;
  torque_limit?: number | null;
}

export interface MotionPreview {
  time_s: (number)[];
  joints: (MotionJoint)[];
}

export interface NotCompared {
  quantity: string;
  reason: string;
  next_command: string | null;
}

export interface NotDeclared {
  names: (string)[];
  start: (string)[];
  first: string | null;
}

export interface PackedIndices {
  type: "u16" | "u32";
  data: string;
}

export interface PackedVectors {
  type: "i16";
  data: string;
  scale?: number | null;
  offset?: (number)[] | null;
}

export interface PagePayload {
  robot: string;
  revision?: string | null;
  contract_id: string;
  state: "stop" | "warn" | "neutral" | "go";
  headline: string;
  qualifier: string;
  scored: number | null;
  violations: number;
  warnings: number;
  unchecked: number;
  adds_up: (AddsUpRow)[];
  cards: (Card)[];
  accepted?: (AcceptedRow)[];
  accepted_scored?: number | null;
  notes?: (string)[];
  included_files?: (string)[];
  model_changed?: boolean;
  joints: (RobotJoint)[];
  closing_joints?: (RobotJoint)[];
  links: (RobotLink)[];
  collision_pairs?: (CollisionPairRow)[];
  params?: (RobotParam)[];
  forces?: ForceDocument | null;
  materials?: (MaterialOption)[];
  material_compare?: (MaterialCompare)[];
  support_polygon?: SupportPolygon | null;
  graph: Graph;
  robot_graph?: RobotGraph | null;
  budgets: (BudgetRow)[];
  power_stages?: (PowerStage)[];
  power_columns?: (PowerColumn)[];
  power_stress?: (PowerStress)[];
  power_pack?: PowerPack | null;
  wiring_devices?: (WiringDevice)[];
  wiring_wires?: (WiringWire)[];
  wiring_pins?: (WiringPinFact)[];
  wiring_findings?: (WiringFinding)[];
  controls_motors?: (ControlsMotor)[];
  controls_joints?: (ControlsJoint)[];
  constraints: (Constraint)[];
  setup: (SetupGap)[];
  requirements?: (RequirementRow)[];
  scene: ScenePayload | null;
  modes: (string)[];
  mode_labels: Record<string, string>;
  command_modes: Record<string, string>;
  faces: Faces;
  cli_line: string | null;
  document_identity: string;
}

export interface PlanFace {
  title: string;
  cli: string;
  outcomes: (AssertionOutcome)[] | null;
}

export interface PlanPayload {
  format_version: string;
  schema_version: string;
  cli_line?: string | null;
  robot: string;
  verdict: "REFUSED" | "NO-GO" | "GO_WITH_NOTES" | "GO" | "NOT_SCORED";
  exit_code: number;
  counts: Counts;
  scored: number | null;
  findings: (Finding)[];
  accepted?: (Finding)[] | null;
  accepted_unmatched?: (UnmatchedAccepted)[] | null;
  not_compared?: (NotCompared)[];
  artifact_type: "lockwire-plan-report";
  outcomes?: (AssertionOutcome)[] | null;
  steps?: (PlanStepPayload)[];
  finding_labels?: (FindingLabel)[];
  motion?: MotionPreview | null;
}

export interface PlanStepPayload {
  path: string;
  status: "PASS" | "FAIL" | "UNSCORED" | "ERROR";
  not_scored_reason: string | null;
  targets?: (Target)[];
}

export interface PowerColumn {
  rail: string;
  label: string;
  light_w: number;
  typical_w: number;
  max_w: number;
  typical_from_plan: boolean;
}

export interface PowerLoad {
  id: string;
  watts: number | null;
}

export interface PowerPack {
  voltage_v: number | null;
  capacity_wh: number;
  reserve_pct: number | null;
  usable_wh: number;
  plan_need_wh: number | null;
}

export interface PowerStage {
  rail: string;
  label: string;
  depth: number;
  fed_by: string | null;
  volts_in: number | null;
  volts_out: number | null;
  amps_out: number | null;
  efficiency: number;
  watts_out: number;
  watts_in: number;
  watts_lost: number;
  capacity_w: number;
  unknown_loads: number;
  loads: (PowerLoad)[];
}

export interface PowerStress {
  part: string;
  quantity: string;
  value: number;
  rating: number;
  unit: string;
  pct: number;
  source: string;
  over_advice: boolean;
}

export interface Provenance {
  witness?: string | null;
  source: string;
  locked_at: string;
  bag_sha256?: string | null;
  conditions?: Record<string, number> | null;
  note?: string | null;
  compared_from?: string | null;
  reviews?: (ReviewNote)[] | null;
}

export interface Quantity {
  value: number;
  unit: string;
  frame?: string | null;
}

export interface RailSweepPoint {
  load: number;
  volts: number;
}

export interface RecordComparison {
  format_version: string;
  schema_version: string;
  cli_line?: string | null;
  robot: string;
  verdict: "REFUSED" | "NO-GO" | "GO_WITH_NOTES" | "GO" | "NOT_SCORED";
  exit_code: number;
  counts: Counts;
  scored: number | null;
  findings: (Finding)[];
  accepted?: (Finding)[] | null;
  accepted_unmatched?: (UnmatchedAccepted)[] | null;
  not_compared?: (NotCompared)[];
  artifact_type: "lockwire-record-comparison";
  facts: (WhatIfFact)[];
  comparisons: (ScoredRecord)[];
}

export interface ReferenceDrawer {
  title: string;
  content: string;
  provenance: string;
  cli_line: string;
}

export interface ReferenceFace {
  title: string;
  devices: (ReferenceFaceDevice)[];
  drawers: (ReferenceDrawer)[];
  power_tree: string | null;
}

export interface ReferenceFaceDevice {
  id: string;
  name: string;
  text: string;
  mount_mm?: (number)[] | null;
}

export interface RequirementRow {
  id: string;
  text: string;
  check: string;
  status: "proven" | "unproven" | "failing";
  why: string;
}

export interface ReviewNote {
  state: "approved" | "questioned";
  witness: string;
  at: string;
  note?: string | null;
}

export interface RobotGraph {
  nodes: (RobotGraphNode)[];
  edges: (RobotGraphEdge)[];
}

export interface RobotGraphEdge {
  from: string;
  to: string;
  kind: "structure" | "drives" | "mounts" | "power" | "signal" | "depends";
}

export interface RobotGraphNode {
  id: string;
  kind: "link" | "joint" | "device" | "connector" | "host" | "bus" | "rail" | "battery" | "wire" | "code";
  label: string;
}

export interface RobotJoint {
  name: string;
  type: "fixed" | "revolute" | "continuous" | "prismatic" | "floating" | "planar" | "ball";
  parent: string;
  child: string;
  parent_name: string;
  child_name: string;
  position: (number)[];
  axis: (number)[];
  rpy?: (number)[];
  origin_mm?: (number)[];
  lower: number | null;
  upper: number | null;
  effort: number | null;
  headroom?: JointHeadroom | null;
  tip?: TipReadout | null;
}

export interface RobotLink {
  name: string;
  position: (number)[];
  rotation?: (number)[] | null;
  solids?: (LinkSolid)[];
  com?: (number)[] | null;
  mass_note?: string | null;
}

export interface RobotParam {
  name: string;
  value: number;
  unit?: string | null;
}

export interface SceneGroup {
  id: string;
  label: string;
  kind: "device" | "rail" | "bus" | "link" | "other";
}

export interface SceneLabel {
  part: string;
  severity: string;
  title: string;
  observed: Figure | null;
  comparator: string;
  expected: Figure | null;
}

export interface ScenePart {
  id: string | null;
  node: string;
  name: string;
  state: "fault" | "warn" | "affected" | "ok" | "unchecked" | "plain";
  positions: PackedVectors;
  normals: PackedVectors | null;
  indices: PackedIndices;
  color: (number)[];
  translation: (number)[];
  lenses: ("off" | "mechanical" | "power" | "data" | "health")[];
  group: SceneGroup;
  mount_frame?: string | null;
  triangles_original?: number;
  triangles_shown?: number;
}

export interface ScenePayload {
  asset_path?: string | null;
  asset_sha256?: string | null;
  expected_asset_sha256?: string | null;
  source: string;
  hash: string;
  parts: (ScenePart)[];
  labels: (SceneLabel)[];
  scene_only: (string)[];
  contract_only: (string)[];
  bounds: ((number)[])[];
  triangles: number;
  vertices: number;
  display_triangles: number;
  triangles_original?: number;
  triangles_shown?: number;
  simplified?: boolean;
  honesty: string;
}

export interface SceneUnchanged {
  unchanged: true;
  asset_path?: string | null;
  asset_sha256?: string | null;
  expected_asset_sha256?: string | null;
}

export interface ScoredRecord {
  quantity: string;
  observed: string;
  expected: string;
  margin: string;
  provenance?: Provenance | null;
  observed_quantity?: Quantity | null;
  expected_quantity?: Quantity | null;
  uncertainty?: Quantity | null;
  detail?: string | null;
  unsolved_poses?: (UnsolvedPose)[];
}

export interface SetupGap {
  title: string;
  why: string;
  snippet: string;
}

export interface StanceCase {
  case: string;
  label: string;
  feet: (string)[];
  forces: (number)[] | null;
  note: string;
}

export interface StanceFoot {
  name: string;
  link: string;
  shape: string;
  position_m: (number)[];
  height_range_m: (number)[] | null;
  fore_aft_travel_m: number | null;
  swept: string;
}

export interface StanceRecord {
  feet: (StanceFoot)[];
  com_m: (number)[] | null;
  weight_n: number | null;
  cases: (StanceCase)[];
  balance_margin_m: number | null;
  reason: string | null;
}

export interface StandingRow {
  joint: string;
  case: string;
  feet: (string)[];
  leg: string;
  foot_force_n: number;
  at_file_nm: number | null;
  peak_nm: number;
  peak_pose_deg: Record<string, number>;
  limit_nm: number;
  share: number;
  passed: boolean;
}

export interface StartPayload {
  path: string;
  revision: string;
  written: boolean;
  note?: string | null;
  mesh_gap?: MeshGap | null;
}

export interface Starter {
  name: string;
  title: string;
  based_on: string;
}

export interface StartersPayload {
  starters: (Starter)[];
}

export interface StockOption {
  id: string;
  name: string;
  dimensions: (string)[];
  mass_from: "material" | "mass_per_length";
  outline_only: boolean;
}

export interface SupportPolygon {
  z: number;
  points: ((number)[])[];
}

export interface SwapCandidate {
  id: string;
  name: string;
  label: "cited" | "unverified";
  status: "fit" | "tight" | "too weak";
  stall_nm: number;
  ratio: number;
  mass_g: number;
  flags: (string)[];
}

export interface SwapKnockOn {
  joint: string;
  before_nm: number | null;
  after_nm: number | null;
  status: "fit" | "tight" | "too weak" | null;
  was: "fit" | "tight" | "too weak" | null;
  ratio: number | null;
  dropped: boolean;
}

export interface SwapPreviewPayload {
  joint: string;
  current: string | null;
  load_nm: number;
  load_basis: string | null;
  chosen: string | null;
  delta_g: number;
  candidates: (SwapCandidate)[];
  knock_on: (SwapKnockOn)[];
  notes: (string)[];
}

export interface Target {
  kind: "joint" | "link" | "device" | "rail";
  id: string;
  label: string;
  parts?: (string)[];
}

export interface TipReadout {
  xyz: (number)[];
  per_unit: (number)[];
}

export interface UnmatchedAccepted {
  id: string;
  observed: string;
  kind: "fires_again" | "not_in_this_run";
}

export interface UnsolvedPose {
  reason: "cannot be assembled" | "near lock" | "reached only through a lock" | "pin limit";
  angles_deg: Record<string, number>;
}

export interface WhatIfFact {
  quantity: string;
  kind: "finding" | "passed_comparison";
  severity: string | null;
  source: string | null;
  witness: string | null;
  provenance_state: "recorded" | "missing_evidence";
}

export interface WhatIfPayload {
  format_version: string;
  schema_version: string;
  cli_line?: string | null;
  artifact_type: "lockwire-what-if-report";
  current: RecordComparison;
  proposed: RecordComparison;
  diff: string;
}

export interface WiringConnector {
  name: string;
  pins: (WiringPin)[];
  card?: (CardPin)[];
  type?: string | null;
}

export interface WiringDevice {
  id: string;
  name: string;
  connectors: (WiringConnector)[];
}

export interface WiringFinding {
  wire: string;
  wire_name: string;
  problem: string;
  limit: string;
}

export interface WiringPin {
  key: string;
  label: string;
}

export interface WiringPinFact {
  key: string;
  level_v?: number | null;
  limit_v?: number | null;
  drives?: boolean;
  receives?: boolean;
}

export interface WiringWire {
  id: string;
  name: string;
  from_pin: string;
  to_pin: string;
  rail: string | null;
  rail_label: string | null;
  net: string | null;
  awg?: number | null;
}

export const VERDICT_EXIT_CODES = {
  "REFUSED": 2,
  "NO-GO": 1,
  "GO_WITH_NOTES": 0,
  "GO": 0,
  "NOT_SCORED": 3
} as const satisfies Record<CheckPayload["verdict"], number>;

export type MachineDocument = WhatIfPayload | CheckPayload | PlanPayload | DescribePayload | EditPayload;
