import com.sun.source.tree.ClassTree;
import com.sun.source.tree.MemberSelectTree;
import com.sun.source.tree.MemberReferenceTree;
import com.sun.source.tree.MethodInvocationTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.VariableTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.TreeScanner;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.Set;
import javax.lang.model.element.Modifier;
import javax.tools.ToolProvider;

// R01. Only parse the two submitted sources. No annotation processing or class loading.
class Structure {
    private static boolean inspect(ClassTree owner) {
        if (owner.getSimpleName().contentEquals("TaskOrder")) {
            // The original HashMap happens to yield ascending IDs for small boards.
            // A sort on position alone can pass every HTTP example by accident.
            var access = new TreeScanner<Void, Void>() {
                boolean usesId;
                @Override public Void visitMemberReference(MemberReferenceTree ref, Void unused) {
                    if (ref.getName().contentEquals("id")) usesId = true;
                    return super.visitMemberReference(ref, unused);
                }
                @Override public Void visitMethodInvocation(MethodInvocationTree call, Void unused) {
                    if (call.getMethodSelect() instanceof MemberSelectTree name
                            && name.getIdentifier().contentEquals("id")
                            && call.getArguments().isEmpty()) usesId = true;
                    return super.visitMethodInvocation(call, unused);
                }
            };
            access.scan(owner, null);
            return access.usesId && owner.getModifiers().getFlags().equals(Set.of(Modifier.FINAL))
                    && owner.getMembers().stream().anyMatch(member ->
                        member instanceof VariableTree field
                        && field.getName().contentEquals("DISPLAY")
                        && field.getModifiers().getFlags().containsAll(Set.of(Modifier.STATIC, Modifier.FINAL))
                        && field.getType().toString().replace("java.util.", "").equals("Comparator<Task>"));
        }
        if (!owner.getSimpleName().contentEquals("TaskBoard")) return false;
        boolean sorted = false;
        for (var member : owner.getMembers()) {
            if (member instanceof VariableTree field &&
                    (field.getName().contentEquals("DISPLAY_ORDER")
                    || field.getType().toString().replace("java.util.", "").startsWith("Comparator<"))) {
                return false;
            }
            if (member instanceof MethodTree method && method.getName().contentEquals("list")
                    && method.getParameters().isEmpty()) {
                var scan = new TreeScanner<Void, Void>() {
                    boolean found;
                    @Override public Void visitMethodInvocation(MethodInvocationTree call, Void unused) {
                        if (call.getMethodSelect() instanceof MemberSelectTree name
                                && name.getIdentifier().contentEquals("sorted")
                                && call.getArguments().size() == 1
                                && call.getArguments().getFirst().toString().equals("TaskOrder.DISPLAY")) {
                            found = true;
                        }
                        return super.visitMethodInvocation(call, unused);
                    }
                };
                scan.scan(method.getBody(), null);
                sorted = scan.found;
            }
        }
        return sorted;
    }

    public static void main(String[] args) throws IOException {
        var compiler = ToolProvider.getSystemJavaCompiler();
        try (var files = compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8)) {
            var task = (JavacTask) compiler.getTask(null, files, null, null, null,
                    files.getJavaFileObjects("TaskBoard.java", "TaskOrder.java"));
            var found = new java.util.HashSet<String>();
            for (var unit : task.parse()) {
                if (!"org.example.taskboard".equals(String.valueOf(unit.getPackageName()))) continue;
                for (var type : unit.getTypeDecls()) {
                    if (type instanceof ClassTree owner && inspect(owner)) {
                        found.add(owner.getSimpleName().toString());
                    }
                }
            }
            System.out.println(found.size() == 2 ? "PASS" : "FAIL");
        }
    }
}
