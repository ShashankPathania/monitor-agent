import assert from "node:assert/strict";
import test from "node:test";
import type { WorkflowVariableCatalog } from "../types";
import {
  filterAndGroupVariables,
  insertVariableToken,
  previewColumnValue,
  resolveContextPath,
  validateColumnTemplates,
} from "../workflowVariables";

const MOCK_CATALOG: WorkflowVariableCatalog = {
  trigger_type: "site_change",
  target_node_id: "log_to_sheets",
  categories: ["Site", "Change", "Analysis", "Workflow", "Previous Node Outputs"],
  aliases: {
    site_url: "site.url",
    change_summary: "analysis.summary",
  },
  variables: [
    {
      path: "site.url",
      token: "{{site.url}}",
      category: "Site",
      label: "Site → URL",
      short_label: "URL",
      type: "string",
      description: "Monitored site URL",
    },
    {
      path: "change_id",
      token: "{{change_id}}",
      category: "Change",
      label: "Change → ID",
      short_label: "ID",
      type: "integer",
      description: "Change record ID",
    },
    {
      path: "analysis.summary",
      token: "{{analysis.summary}}",
      category: "Analysis",
      label: "Analysis → Summary",
      short_label: "Summary",
      type: "string",
      description: "Analyst summary",
    },
    {
      path: "workflow.started_at",
      token: "{{workflow.started_at}}",
      category: "Workflow",
      label: "Workflow → Timestamp",
      short_label: "Timestamp",
      type: "string",
      description: "Run timestamp",
    },
    {
      path: "nodes.ai_analysis.business_impact",
      token: "{{nodes.ai_analysis.business_impact}}",
      category: "Previous Node Outputs",
      group: "Ai Analysis",
      node_id: "ai_analysis",
      label: "Ai Analysis → Business Impact",
      short_label: "Business Impact",
      type: "string",
      description: "Business impact from AI node",
    },
  ],
  sample_context: {
    site: { url: "https://example.com/pricing" },
    change_id: 42,
    analysis: { summary: "Price dropped from $99 to $79" },
    workflow: { started_at: "2026-12-05T09:00:00" },
    nodes: {
      ai_analysis: {
        business_impact: "Higher conversion potential on Pro tier",
      },
    },
  },
};

test("insertVariableToken generates clean expressions on empty, appended, and cursor inputs", () => {
  assert.equal(insertVariableToken("", "{{site.url}}"), "{{site.url}}");
  assert.equal(
    insertVariableToken("Alert:", "{{analysis.summary}}"),
    "Alert: {{analysis.summary}}",
  );
  assert.equal(
    insertVariableToken("URL=[]!", "{{site.url}}", 5, 5),
    "URL=[{{site.url}}]!",
  );
});

test("resolveContextPath resolves nested paths and legacy aliases", () => {
  assert.deepEqual(
    resolveContextPath(MOCK_CATALOG.sample_context, "nodes.ai_analysis.business_impact"),
    { found: true, value: "Higher conversion potential on Pro tier" },
  );
  assert.deepEqual(
    resolveContextPath(MOCK_CATALOG.sample_context, "site_url", MOCK_CATALOG.aliases),
    { found: true, value: "https://example.com/pricing" },
  );
  assert.deepEqual(
    resolveContextPath(MOCK_CATALOG.sample_context, "nodes.missing.field"),
    { found: false, value: undefined },
  );
});

test("previewColumnValue resolves known expressions and never blanks unresolved variables", () => {
  const okRes = previewColumnValue(
    "{{site.url}} — {{nodes.ai_analysis.business_impact}}",
    MOCK_CATALOG.sample_context,
    MOCK_CATALOG,
  );
  assert.equal(okRes.ok, true);
  assert.equal(
    okRes.previewText,
    "https://example.com/pricing — Higher conversion potential on Pro tier",
  );
  assert.deepEqual(okRes.unresolved, []);

  const missingRes = previewColumnValue(
    "{{nodes.ai_analysis.nonexistent}}",
    MOCK_CATALOG.sample_context,
    MOCK_CATALOG,
  );
  assert.equal(missingRes.ok, false);
  assert.equal(missingRes.unavailable, false);
  assert.equal(missingRes.previewText, "[unresolved: {{nodes.ai_analysis.nonexistent}}]");
  assert.deepEqual(missingRes.unresolved, ["nodes.ai_analysis.nonexistent"]);
  assert.equal(missingRes.validationErrors.length, 1);

  const offlineRes = previewColumnValue("{{site.url}}", null, null);
  assert.equal(offlineRes.ok, false);
  assert.equal(offlineRes.unavailable, true);
  assert.equal(offlineRes.previewText, "Preview unavailable (variable catalog offline)");
  assert.deepEqual(offlineRes.unresolved, []);
  assert.deepEqual(offlineRes.validationErrors, []);
});

test("validateColumnTemplates flags unknown variables, invalid syntax, and unclosed braces", () => {
  assert.deepEqual(validateColumnTemplates("{{site.url}}", MOCK_CATALOG), []);
  assert.deepEqual(validateColumnTemplates("{{change_summary}}", MOCK_CATALOG), []);

  const unknownErr = validateColumnTemplates("{{site.unknown}}", MOCK_CATALOG);
  assert.equal(unknownErr.length, 1);
  assert.match(unknownErr[0], /Unknown or unavailable variable/);

  const unclosedErr = validateColumnTemplates("{{site.url", MOCK_CATALOG);
  assert.equal(unclosedErr.length, 1);
  assert.match(unclosedErr[0], /Unclosed/);

  const badSyntaxErr = validateColumnTemplates("{{bad-key!}}", MOCK_CATALOG);
  assert.equal(badSyntaxErr.length, 1);
  assert.match(badSyntaxErr[0], /Invalid variable syntax/);
});

test("filterAndGroupVariables searches labels, paths, and descriptions cleanly by category", () => {
  const allGroups = filterAndGroupVariables(MOCK_CATALOG.variables, "");
  assert.deepEqual(
    allGroups.map((g) => g.category),
    ["Site", "Change", "Analysis", "Workflow", "Previous Node Outputs"],
  );

  const impactGroups = filterAndGroupVariables(MOCK_CATALOG.variables, "business impact");
  assert.equal(impactGroups.length, 1);
  assert.equal(impactGroups[0].category, "Previous Node Outputs");
  assert.equal(impactGroups[0].items[0].token, "{{nodes.ai_analysis.business_impact}}");
});
