plugins {
    id("java")
    id("org.jetbrains.intellij") version "1.17.4"
}

group = "com.repoguard"
version = "0.1.0"

repositories {
    mavenCentral()
}

intellij {
    version.set("2023.3")
    type.set("IC")
    plugins.set(listOf())
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

tasks {
    patchPluginXml {
        sinceBuild.set("231")
        untilBuild.set("253.*")
    }
    buildSearchableOptions {
        enabled = false
    }
}
