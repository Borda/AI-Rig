/** Recipe command-contract injection into skill bodies and role-card dispatch prompts. */
import { expect, it } from "vitest"
import { RECIPE_COMMAND_CONTRACT } from "../../../src/options.ts"
import { createHarness, Project } from "../../helpers/harness.ts"

const CONTRACT_SECTION = `## Command contract\n\n${RECIPE_COMMAND_CONTRACT}`

it("appends the command contract to every skill body in recipe mode and leaves composed bodies unchanged", async () => {
  const recipe = await createHarness(Project.withCommit())
  const composed = await createHarness(Project.withCommit(), { commandStyle: "composed" })
  expect(recipe.skills.length).toBeGreaterThan(0)
  expect(recipe.skills.map((skill) => skill.id)).toEqual(composed.skills.map((skill) => skill.id))
  for (const [index, skill] of recipe.skills.entries()) {
    expect(skill.content).toBe(`${composed.skills[index].content}\n\n${CONTRACT_SECTION}`)
    expect(composed.skills[index].content).not.toContain(CONTRACT_SECTION)
  }
})

it("injects the command contract into the dispatch child prompt only in recipe mode", async () => {
  const recipe = await createHarness(Project.withCommit())
  await recipe.call("rig_dispatch", { role: "rig-investigator", task: "Inspect" })
  const recipePrompt = recipe.childPrompts[recipe.childPrompts.length - 1]?.text ?? ""
  expect(recipePrompt).toContain(RECIPE_COMMAND_CONTRACT)

  const composed = await createHarness(Project.withCommit(), { commandStyle: "composed" })
  await composed.call("rig_dispatch", { role: "rig-investigator", task: "Inspect" })
  const composedPrompt = composed.childPrompts[composed.childPrompts.length - 1]?.text ?? ""
  expect(composedPrompt).not.toContain(RECIPE_COMMAND_CONTRACT)
})
