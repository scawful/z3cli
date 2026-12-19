/**
 * Picker overlays drawn above the prompt line: sessions, models, routing
 * modes, command palette, game references, files and slash commands.
 * PromptInput owns selection, filtering and scroll state; these only draw it.
 */

import React from "react";
import { Box, Text } from "ink";
import { symbols, modelColor, modelSymbol } from "../theme/index.js";
import type { AttachmentMeta, ConstructRef, ModelInfo } from "../ipc/protocol.js";
import type { SessionInfo } from "../commands/index.js";
import type { CommandCatalogEntry } from "../commands/catalog.js";
import { useSettingsContext } from "../contexts/SettingsContext.js";
import { basename, shortenPath } from "../utils/path.js";
import { describeLoadedModelRuntime, modelPickerDescription } from "../utils/models.js";
import { sessionDate, sessionSlug } from "../utils/prompt.js";
import type {
  ConstructMention,
  ConstructSearchResult,
  FileMention,
  PaletteEntry,
} from "../utils/prompt.js";

const COMPLETION_MAX_VISIBLE = 10;

// ---------------------------------------------------------------------------
// Shared pieces
// ---------------------------------------------------------------------------

function PickerFrame({ children }: { children: React.ReactNode }): React.ReactElement {
  const { colors } = useSettingsContext();
  return (
    <Box
      flexDirection="column"
      borderStyle="double"
      borderColor={colors.triforce}
      paddingX={2}
      marginBottom={1}
    >
      {children}
    </Box>
  );
}

function SelectionMarker({
  selected,
  bold = false,
}: {
  selected: boolean;
  bold?: boolean;
}): React.ReactElement {
  const { colors } = useSettingsContext();
  return (
    <Text color={selected ? colors.triforce : colors.dim} bold={bold}>
      {selected ? symbols.arrowRight : " "}
    </Text>
  );
}

function HiddenRowCount({
  count,
  direction,
}: {
  count: number;
  direction: "above" | "below";
}): React.ReactElement | null {
  if (count <= 0) return null;
  return <Text dimColor>  {symbols.triforceSmall} {count} more {direction}</Text>;
}

function EmptyPickerRow({ label }: { label: string }): React.ReactElement {
  return (
    <Box paddingY={1}>
      <Text dimColor>  {label}</Text>
    </Box>
  );
}

function PickerHint({ children }: { children: React.ReactNode }): React.ReactElement {
  return (
    <Box marginTop={1}>
      <Text dimColor>{children}</Text>
    </Box>
  );
}

/** Visible slice of a scrolled list. */
function sliceWindow<T>(entries: T[], start: number, maxVisible: number): { end: number; visible: T[] } {
  const end = Math.min(entries.length, start + maxVisible);
  return { end, visible: entries.slice(start, end) };
}

interface ScrolledPickerProps {
  scrollOffset: number;
  maxVisible: number;
  selectedIndex: number;
}

// ---------------------------------------------------------------------------
// Session picker
// ---------------------------------------------------------------------------

interface SessionPickerProps extends ScrolledPickerProps {
  sessions: SessionInfo[];
  totalCount: number;
  filter: string;
}

export function SessionPicker({
  sessions,
  totalCount,
  filter,
  scrollOffset,
  maxVisible,
  selectedIndex,
}: SessionPickerProps): React.ReactElement {
  const { colors } = useSettingsContext();
  const { end, visible } = sliceWindow(sessions, scrollOffset, maxVisible);
  return (
    <PickerFrame>
      <Box gap={1} marginBottom={1}>
        <Text bold color={colors.triforce}>{symbols.triforce} Resume session</Text>
        <Text dimColor>({sessions.length}/{totalCount})</Text>
      </Box>
      <Box marginBottom={1}>
        <Text dimColor>filter: </Text>
        <Text color={colors.text}>{filter || "(all sessions)"}</Text>
      </Box>
      <HiddenRowCount count={scrollOffset} direction="above" />
      {sessions.length === 0 ? <EmptyPickerRow label="no sessions match that filter" /> : null}
      {visible.map((session, vi) => {
        const isSelected = vi + scrollOffset === selectedIndex;
        const sessionModelColor = modelColor(session.activeModel, colors);
        return (
          <Box key={session.name} flexDirection="column" paddingY={0}>
            <Box gap={1}>
              <SelectionMarker selected={isSelected} />
              <Text color={isSelected ? colors.text : colors.muted} bold={isSelected}>
                {sessionSlug(session.name).padEnd(18)}
              </Text>
              <Text dimColor>{sessionDate(session.updated || session.started).padEnd(12)}</Text>
              <Text color={isSelected ? sessionModelColor : colors.muted} bold={isSelected}>
                {session.activeModel}
              </Text>
              <Text dimColor>{session.messages}m {session.toolCalls}t</Text>
            </Box>
            {isSelected && (session.workspace || session.preview) ? (
              <Box paddingLeft={2} flexDirection="column">
                {session.workspace ? (
                  <Text dimColor italic>{shortenPath(session.workspace)}</Text>
                ) : null}
                {session.preview ? (
                  <Text dimColor>"{session.preview}"</Text>
                ) : null}
              </Box>
            ) : null}
          </Box>
        );
      })}
      <HiddenRowCount count={sessions.length - end} direction="below" />
      <PickerHint>↑↓ navigate {symbols.dot} Enter resume</PickerHint>
    </PickerFrame>
  );
}

// ---------------------------------------------------------------------------
// Model picker
// ---------------------------------------------------------------------------

export function ModelPicker({
  models,
  activeModel,
  selectedIndex,
}: {
  models: ModelInfo[];
  activeModel: string;
  selectedIndex: number;
}): React.ReactElement {
  const { colors } = useSettingsContext();
  return (
    <PickerFrame>
      <Box gap={1} marginBottom={1}>
        <Text bold color={colors.triforce}>{symbols.triforce} Select model</Text>
      </Box>
      {models.map((modelInfo, i) => {
        const isSelected = i === selectedIndex;
        const description = modelPickerDescription(modelInfo);
        const runtime = describeLoadedModelRuntime(modelInfo);
        return (
          <Box key={modelInfo.name} gap={1}>
            <SelectionMarker selected={isSelected} />
            <Text color={modelColor(modelInfo.name, colors)}>{modelSymbol(modelInfo.name)}</Text>
            <Text
              color={isSelected ? modelColor(modelInfo.name, colors) : colors.muted}
              bold={isSelected}
            >
              {modelInfo.name.padEnd(18)}
            </Text>
            {description ? <Text dimColor>{description}</Text> : null}
            {runtime ? <Text color={colors.success}> {runtime}</Text> : null}
            {modelInfo.loaded ? <Text color={colors.success}> {symbols.dot}</Text> : null}
            {modelInfo.toolsEnabled ? <Text color={colors.tool}> {symbols.sword}</Text> : null}
            {modelInfo.name === activeModel ? (
              <Text color={colors.triforce}> {symbols.triforceSmall}</Text>
            ) : null}
          </Box>
        );
      })}
      <PickerHint>↑↓ navigate {symbols.dot} Enter select {symbols.dot} U unload loaded model</PickerHint>
    </PickerFrame>
  );
}

// ---------------------------------------------------------------------------
// Routing mode picker
// ---------------------------------------------------------------------------

export function ModePicker({
  modes,
  activeMode,
  selectedIndex,
}: {
  modes: ReadonlyArray<{ name: string; description: string }>;
  activeMode: string;
  selectedIndex: number;
}): React.ReactElement {
  const { colors } = useSettingsContext();
  return (
    <PickerFrame>
      <Box gap={1} marginBottom={1}>
        <Text bold color={colors.triforce}>{symbols.triforce} Select routing mode</Text>
      </Box>
      {modes.map((modeDef, i) => {
        const isSelected = i === selectedIndex;
        return (
          <Box key={modeDef.name} gap={1}>
            <SelectionMarker selected={isSelected} />
            <Text color={isSelected ? colors.accent : colors.muted} bold={isSelected}>
              {modeDef.name.padEnd(14)}
            </Text>
            <Text dimColor>{modeDef.description}</Text>
            {modeDef.name === activeMode ? (
              <Text color={colors.triforce}> {symbols.triforceSmall}</Text>
            ) : null}
          </Box>
        );
      })}
      <PickerHint>↑↓ navigate {symbols.dot} Enter select</PickerHint>
    </PickerFrame>
  );
}

// ---------------------------------------------------------------------------
// Command palette
// ---------------------------------------------------------------------------

interface CommandPaletteProps extends ScrolledPickerProps {
  entries: PaletteEntry[];
  filter: string;
}

export function CommandPalette({
  entries,
  filter,
  scrollOffset,
  maxVisible,
  selectedIndex,
}: CommandPaletteProps): React.ReactElement {
  const { colors } = useSettingsContext();
  const { end, visible } = sliceWindow(entries, scrollOffset, maxVisible);
  return (
    <PickerFrame>
      <Box gap={1} marginBottom={1}>
        <Text bold color={colors.triforce}>{symbols.triforce} Command palette</Text>
      </Box>
      <Box marginBottom={1}>
        <Text dimColor>filter: </Text>
        <Text color={colors.text}>{filter || "(all actions)"}</Text>
      </Box>
      <HiddenRowCount count={scrollOffset} direction="above" />
      {visible.length === 0 ? <EmptyPickerRow label="no actions match that filter" /> : null}
      {visible.map((entry, vi) => {
        const isSelected = vi + scrollOffset === selectedIndex;
        return (
          <Box key={entry.key} gap={1}>
            <SelectionMarker selected={isSelected} />
            <Text color={isSelected ? colors.text : colors.muted} bold={isSelected}>
              {entry.label.padEnd(20)}
            </Text>
            <Text color={isSelected ? colors.accent : colors.muted}>{entry.description}</Text>
          </Box>
        );
      })}
      <HiddenRowCount count={entries.length - end} direction="below" />
      <PickerHint>type to filter {symbols.dot} ↑↓ navigate {symbols.dot} Enter run</PickerHint>
    </PickerFrame>
  );
}

// ---------------------------------------------------------------------------
// Game reference (#kind:query) picker
// ---------------------------------------------------------------------------

/** One-line guidance under the construct picker title, empty when none applies. */
function describeConstructSearch(
  mention: ConstructMention | null,
  search: ConstructSearchResult,
  loadError: string,
): { text: string; tone: "dim" | "warning" | "success" } {
  if (!mention || loadError) return { text: "", tone: "dim" };
  const query = mention.query.trim();
  if (!query) return { text: `browse ${mention.kind} refs`, tone: "dim" };
  if (search.totalCount === 0) return { text: "no project refs match that query", tone: "warning" };
  if (search.ambiguous) {
    const visibleCount = Math.min(search.totalCount, 200);
    return { text: `${visibleCount} close matches - choose one or keep typing`, tone: "warning" };
  }
  if (search.exactCount === 1) return { text: "exact project match - Enter attaches", tone: "success" };
  if (search.totalCount === 1) return { text: "best project match - Enter attaches", tone: "success" };
  return {
    text: `${Math.min(search.totalCount, 200)} matches - Enter attaches the highlighted ref`,
    tone: "success",
  };
}

interface ConstructPickerProps extends ScrolledPickerProps {
  mention: ConstructMention | null;
  search: ConstructSearchResult;
  workspace: string;
  loadError: string;
  attachedRefs: ConstructRef[];
}

export function ConstructPicker({
  mention,
  search,
  workspace,
  loadError,
  attachedRefs,
  scrollOffset,
  maxVisible,
  selectedIndex,
}: ConstructPickerProps): React.ReactElement {
  const { colors } = useSettingsContext();
  const matches = search.matches;
  const { end, visible } = sliceWindow(matches, scrollOffset, maxVisible);
  const status = describeConstructSearch(mention, search, loadError);
  return (
    <PickerFrame>
      <Box gap={1} marginBottom={1}>
        <Text bold color={colors.triforce}>
          {symbols.triforce} {search.ambiguous ? "Disambiguate reference" : "Game reference"}
        </Text>
        <Text color={colors.text}>#{mention?.kind}:{mention?.query || ""}</Text>
        {search.totalCount > 0 ? <Text dimColor>({search.totalCount})</Text> : null}
      </Box>
      <Box marginBottom={1}>
        <Text dimColor>project: </Text>
        <Text dimColor>{shortenPath(workspace)}</Text>
      </Box>
      {status.text ? (
        <Box marginBottom={1}>
          <Text color={colors[status.tone]}>{status.text}</Text>
        </Box>
      ) : null}
      {loadError ? (
        <Text color={colors.warning}>  construct index unavailable: {loadError}</Text>
      ) : null}
      <HiddenRowCount count={scrollOffset} direction="above" />
      {visible.length === 0 && !loadError ? <EmptyPickerRow label="no constructs match that query" /> : null}
      {visible.map((candidate, vi) => {
        const isSelected = vi + scrollOffset === selectedIndex;
        const isAttached = attachedRefs.some((ref) => (
          ref.kind === candidate.kind && (ref.id ?? ref.query) === candidate.id
        ));
        const candidateMeta = [candidate.source, candidate.detail].filter(Boolean).join(" · ");
        return (
          <Box key={candidate.token} flexDirection="column">
            <Box gap={1}>
              <SelectionMarker selected={isSelected} />
              <Text color={isSelected ? colors.text : colors.muted} bold={isSelected}>
                {candidate.token}
              </Text>
              <Text dimColor>{candidate.label}</Text>
              {isAttached ? <Text color={colors.success}>attached</Text> : null}
            </Box>
            {candidateMeta ? (
              <Box paddingLeft={2}>
                <Text color={isSelected ? colors.accent : colors.muted}>{candidateMeta}</Text>
              </Box>
            ) : null}
          </Box>
        );
      })}
      <HiddenRowCount count={matches.length - end} direction="below" />
      <PickerHint>
        type to refine {symbols.dot} ↑↓ navigate {symbols.dot} Tab/Enter attach
        {search.ambiguous ? ` ${symbols.dot} ambiguous matches stay visible until you choose` : ""}
      </PickerHint>
    </PickerFrame>
  );
}

// ---------------------------------------------------------------------------
// File (@path) picker
// ---------------------------------------------------------------------------

interface FilePickerProps extends ScrolledPickerProps {
  mention: FileMention | null;
  matches: string[];
  workspace: string;
  loadError: string;
  attachmentMeta: Record<string, AttachmentMeta>;
  attachedFiles: string[];
}

export function FilePicker({
  mention,
  matches,
  workspace,
  loadError,
  attachmentMeta,
  attachedFiles,
  scrollOffset,
  maxVisible,
  selectedIndex,
}: FilePickerProps): React.ReactElement {
  const { colors } = useSettingsContext();
  const { end, visible } = sliceWindow(matches, scrollOffset, maxVisible);
  return (
    <PickerFrame>
      <Box gap={1} marginBottom={1}>
        <Text bold color={colors.triforce}>{symbols.triforce} File reference</Text>
        <Text color={colors.text}>@{mention?.query || ""}</Text>
      </Box>
      <Box marginBottom={1}>
        <Text dimColor>workspace: </Text>
        <Text dimColor>{shortenPath(workspace)}</Text>
      </Box>
      {loadError ? (
        <Text color={colors.warning}>  file index unavailable: {loadError}</Text>
      ) : null}
      <HiddenRowCount count={scrollOffset} direction="above" />
      {visible.length === 0 && !loadError ? <EmptyPickerRow label="no files match that query" /> : null}
      {visible.map((path, vi) => {
        const isSelected = vi + scrollOffset === selectedIndex;
        const meta = attachmentMeta[path];
        return (
          <Box key={path} gap={1}>
            <SelectionMarker selected={isSelected} />
            <Text color={isSelected ? colors.text : colors.muted} bold={isSelected}>
              {basename(path)}
            </Text>
            <Text dimColor>{path}</Text>
            {meta && meta.lines > 0 ? <Text dimColor>{meta.lines}L</Text> : null}
            {attachedFiles.includes(path) ? <Text color={colors.success}>attached</Text> : null}
          </Box>
        );
      })}
      <HiddenRowCount count={matches.length - end} direction="below" />
      <PickerHint>type to refine {symbols.dot} ↑↓ navigate {symbols.dot} Tab/Enter attach</PickerHint>
    </PickerFrame>
  );
}

// ---------------------------------------------------------------------------
// Slash-command completions
// ---------------------------------------------------------------------------

export function CommandCompletions({
  completions,
  selectedIndex,
}: {
  completions: CommandCatalogEntry[];
  selectedIndex: number;
}): React.ReactElement {
  const { colors } = useSettingsContext();
  // Keep the highlighted row about four lines from the top while scrolling.
  const start = Math.max(
    0,
    Math.min(selectedIndex - 4, completions.length - COMPLETION_MAX_VISIBLE),
  );
  const { end, visible } = sliceWindow(completions, start, COMPLETION_MAX_VISIBLE);
  return (
    <PickerFrame>
      <HiddenRowCount count={start} direction="above" />
      {visible.map((cmd, vi) => {
        const isSelected = vi + start === selectedIndex;
        return (
          <Box key={cmd.name} gap={1}>
            <SelectionMarker selected={isSelected} bold={isSelected} />
            <Text color={isSelected ? colors.text : colors.muted} bold={isSelected}>
              {cmd.name.padEnd(14)}
            </Text>
            {cmd.args ? <Text color={isSelected ? colors.accent : colors.muted}>{cmd.args.padEnd(14)}</Text> : <Text>{"".padEnd(14)}</Text>}
            <Text dimColor>{cmd.description}</Text>
          </Box>
        );
      })}
      <HiddenRowCount count={completions.length - end} direction="below" />
    </PickerFrame>
  );
}
