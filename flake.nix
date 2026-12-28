{
  description = "dotkit: the shared base of an Apple Silicon Mac setup";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

    nix-darwin = {
      url = "github:nix-darwin/nix-darwin/master";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    home-manager = {
      url = "github:nix-community/home-manager/master";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # zsh plugins for nix/modules/zsh. Each URL has a commit, so `nix flake
    # update` does not change them. To update a plugin, review the new commits,
    # put the new commit here, and apply. The comment is the release that
    # `git describe --tags` shows for the commit.
    zsh-completions = {
      # 0.36.0-198
      url = "github:zsh-users/zsh-completions/496e684ffa1bc6bb7f89aada79943a40f10b2a00";
      flake = false;
    };
    zsh-history-substring-search = {
      # v1.1.0-16
      url = "github:zsh-users/zsh-history-substring-search/a0bdb0d47dbaba31dba2db7af8c48a5d9c74049a";
      flake = false;
    };
    zsh-syntax-highlighting = {
      # 0.8.0-13
      url = "github:zsh-users/zsh-syntax-highlighting/0c549153c86faeac6078497c9c34a4abb11da001";
      flake = false;
    };
    zsh-autosuggestions = {
      # v0.7.1-6
      url = "github:zsh-users/zsh-autosuggestions/85919cd1ffa7d2d5412f6d3fe437ebdbeeec4fc5";
      flake = false;
    };
    zsh-abbr = {
      # v6.5.2-24. The zsh-job-queue submodule is not used, see nix/modules/zsh.
      url = "github:olets/zsh-abbr/ddd0b1b739c4924e7f47d8e34283f113d5ba26cf";
      flake = false;
    };
    zsh-autosuggestions-abbreviations-strategy = {
      # v1.1.2
      url = "github:olets/zsh-autosuggestions-abbreviations-strategy/3ce24713e4a49f9a5060d9016d35f3cd048d1c74";
      flake = false;
    };
  };

  outputs =
    inputs@{
      self,
      nixpkgs,
      nix-darwin,
      home-manager,
      ...
    }:
    let
      system = "aarch64-darwin";
      pkgs = nixpkgs.legacyPackages.${system};

      # The base for nix-darwin. The user flake passes `user` (nix/user.nix of
      # the dotfiles repository) in specialArgs. See templates/default.
      darwinModule =
        { lib, user, ... }:
        {
          imports = [
            home-manager.darwinModules.home-manager
            ./nix/darwin.nix
          ];
          _module.args.dotkitInputs = inputs;

          home-manager = {
            useGlobalPkgs = true;
            useUserPackages = true;
            extraSpecialArgs = {
              inherit user;
              dotkitInputs = inputs;
            };
            sharedModules = [ ./nix/home.nix ];
            # Home Manager does not replace a file that it does not manage, for
            # example a ~/.zshrc from before dotkit. It renames such a file to
            # <name>.before-dotkit and links its own. When that name exists
            # too, the apply stops: move one of the two files.
            backupFileExtension = lib.mkDefault "before-dotkit";
          };
        };

      # A Mac from the template, for `nix flake check`.
      example =
        let
          user = rec {
            name = "example";
            home = "/Users/${name}";
            dotfiles = "${home}/.dotfiles";
          };
        in
        nix-darwin.lib.darwinSystem {
          specialArgs = { inherit user; };
          modules = [
            darwinModule
            ./templates/default/nix/darwin.nix
            { home-manager.users.${user.name} = import ./templates/default/nix/home.nix; }
          ];
        };
    in
    {
      darwinModules.default = darwinModule;

      # The migration wizard of scripts/setup and `dotkit migrate`, for
      # `nix run .#migrate`. It runs with the macOS Python of the Xcode Command
      # Line Tools, so it needs nothing from Nixpkgs. See migrate/dotkit-migrate.
      apps.${system}.migrate = {
        type = "app";
        program = "${self}/migrate/dotkit-migrate";
        meta.description = "The migration wizard of dotkit setup";
      };

      templates.default = {
        path = ./templates/default;
        description = "A dotfiles repository on top of dotkit";
      };

      checks.${system} = {
        example = example.system;
        migrate = pkgs.callPackage ./lib/tests.nix { };
      };

      # CI caches the package from the example Mac, including its TLS patch.
      packages.${system}.ci-mise = example.pkgs.mise;
      formatter.${system} = pkgs.nixfmt;
    };
}
