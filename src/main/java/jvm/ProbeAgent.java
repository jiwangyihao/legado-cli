package legado;

import java.lang.instrument.Instrumentation;
import net.bytebuddy.agent.builder.AgentBuilder;
import net.bytebuddy.asm.Advice;
import static net.bytebuddy.matcher.ElementMatchers.*;

/** Observe actual extraction calls, including failures caught by the app. No second evaluation. */
public final class ProbeAgent {
    public static void premain(String args, Instrumentation inst) {
        new AgentBuilder.Default().disableClassFormatChanges()
            .type(named("io.legado.app.model.analyzeRule.AnalyzeRule"))
            .transform((b,t,l,m,d) -> b.visit(Advice.to(Extract.class).on(
                namedOneOf("getString", "getStringList", "getElements", "getElement", "evalJS", "splitSourceRule")
                    .and(not(isSynthetic())))))
            .type(nameStartsWith("io.legado.app.data.entities.rule.").and(nameEndsWith("Rule")).and(not(isInterface())))
            .transform((b,t,l,m,d) -> b.visit(Advice.to(Field.class).on(nameStartsWith("get").and(returns(String.class)))))
            .type(named("io.legado.app.model.analyzeRule.AnalyzeUrl"))
            .transform((b,t,l,m,d) -> b.visit(Advice.to(Url.class).on(isConstructor().and(takesArgument(0,String.class)).and(not(isSynthetic())))))
            .installOn(inst);
    }
    public static class Field {
        @Advice.OnMethodExit public static void exit(@Advice.Origin("#m") String getter, @Advice.Return String value) {
            Hooks.field(getter, value);
        }
    }
    public static class Url {
        @Advice.OnMethodExit public static void exit(@Advice.Argument(0) String rule, @Advice.This Object url) {
            Hooks.url(rule, url);
        }
    }
    public static class Extract {
        @Advice.OnMethodEnter public static Object enter(@Advice.Origin("#m") String method, @Advice.Argument(0) Object arg) {
            return Hooks.enter(method, arg);
        }
        @Advice.OnMethodExit(onThrowable=Throwable.class) public static void exit(@Advice.Enter Object call,
                @Advice.Return Object result, @Advice.Thrown Throwable thrown) {
            Hooks.exit(call, result, thrown);
        }
    }
}
