# mise from its source release, while Nixpkgs has an older version. The changes
# follow the Nixpkgs update (NixOS/nixpkgs#605148), without the tests, which
# double the build time. When Nixpkgs has this version or a newer one, the
# overlay does nothing: then remove it.
final: prev:
let
  inherit (prev) lib;
  version = "2026.12.18";
  # The default TLS features cannot reach Sigstore on older macOS (jdx/mise#16409).
  features = [
    "rustls-native-roots"
    "vfox/vendored-lua"
    "self_update"
  ];
in
{
  mise =
    if lib.versionOlder prev.mise.version version then
      prev.mise.overrideAttrs (
        finalAttrs: old: {
          inherit version;
          src = old.src.override {
            tag = "v${version}";
            hash = "sha256-Z5i+CiyPxzWCMnq0lwjuJMyrV+MR3T7zIcNijCVaUOg=";
          };
          cargoDeps = final.rustPlatform.fetchCargoVendor {
            inherit (finalAttrs) src;
            name = "mise-${version}-vendor";
            hash = "sha256-PrsJYBkrIF0umhtnJlC7pEW6hWblMG0ZAtwVr4TZuXY=";
          };
          cargoBuildNoDefaultFeatures = true;
          cargoBuildFeatures = (old.cargoBuildFeatures or [ ]) ++ features;
          doCheck = false;
        }
      )
    else
      prev.mise;
}
