# mise from its source release, while Nixpkgs has an older version. The changes
# follow the Nixpkgs update (NixOS/nixpkgs#605148). When Nixpkgs has this
# version or a newer one, the overlay does nothing: then remove it.
final: prev:
let
  inherit (prev) lib;
  version = "2026.12.15";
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
            hash = "sha256-HQ10Jgg5AkIkG9e+ORWfoQiTTFkywj6LgHnj+v/c/8w=";
          };
          cargoDeps = final.rustPlatform.fetchCargoVendor {
            inherit (finalAttrs) src;
            name = "mise-${version}-vendor";
            hash = "sha256-88PQqmwSg42ZLpc7qBXp/RGCF5BMSRkycgOYaJFStaE=";
          };
          cargoBuildNoDefaultFeatures = true;
          cargoBuildFeatures = (old.cargoBuildFeatures or [ ]) ++ features;
          cargoCheckNoDefaultFeatures = true;
          cargoCheckFeatures = (old.cargoCheckFeatures or [ ]) ++ features;
          preCheck = (old.preCheck or "") + ''
            substituteInPlace ./crates/mise-util/src/cmd.rs \
              --replace-fail '"/bin/ps"' '"${final.darwin.ps}/bin/ps"'
          '';
          # The Nix backend tests refuse a temporary directory under /nix, where the build runs.
          checkFlags = old.checkFlags ++ [
            "--skip"
            "backend::nix_backend::"
            "--skip"
            "packages::nix::tests::"
          ];
          # reaches_a_server_that_requires_tls_1_3 needs the native-tls feature of this crate.
          cargoTestFlags = old.cargoTestFlags ++ [ "--package=mise-tls" ];
        }
      )
    else
      prev.mise;
}
