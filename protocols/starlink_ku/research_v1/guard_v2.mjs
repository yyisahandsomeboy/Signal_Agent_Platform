const allowed = new Set(["observe","probe_library","probe_construction","define_constellation","decode_candidate","python_experiment","freeze"].map(name=>"mcp__lab__"+name));
export const inject=["tools"];
export function apply(ctx) { ctx.tools.guard(exec=>allowed.has(exec.name)?undefined:"Use the blinded experiment instruments."); }
