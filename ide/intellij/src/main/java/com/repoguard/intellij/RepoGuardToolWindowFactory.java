package com.repoguard.intellij;

import com.intellij.openapi.project.Project;
import com.intellij.openapi.wm.ToolWindow;
import com.intellij.openapi.wm.ToolWindowFactory;
import com.intellij.ui.content.Content;
import com.intellij.ui.content.ContentFactory;
import org.jetbrains.annotations.NotNull;

/** Registers the RepoGuard tool window in IntelliJ IDEA. */
public final class RepoGuardToolWindowFactory implements ToolWindowFactory {
    @Override
    public void createToolWindowContent(@NotNull Project project, @NotNull ToolWindow toolWindow) {
        RepoGuardPanel panel = new RepoGuardPanel(project);
        Content content = ContentFactory.getInstance().createContent(panel, "RepoGuard", false);
        toolWindow.getContentManager().addContent(content);
    }
}
