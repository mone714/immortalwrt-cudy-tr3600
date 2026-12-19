include $(TOPDIR)/rules.mk

PKG_NAME:=tr3600-mihomo
PKG_VERSION:=1.19.35
PKG_RELEASE:=1

PKG_SOURCE:=mihomo-linux-arm64-v$(PKG_VERSION).gz
PKG_SOURCE_URL:=https://github.com/MetaCubeX/mihomo/releases/download/v$(PKG_VERSION)/
PKG_HASH:=c905e5b269be631c0b0335ea23e26693d168f01ffc6bedcd818f6e7fa86fcf94

PKG_LICENSE:=GPL-3.0-only

include $(INCLUDE_DIR)/package.mk

# Keep the published binary byte for byte.
RSTRIP:=:

define Package/tr3600-mihomo
  SECTION:=net
  CATEGORY:=Network
  TITLE:=Prebuilt arm64 mihomo (Meta) core for OpenClash
  URL:=https://github.com/MetaCubeX/mihomo
  DEPENDS:=@aarch64 +luci-app-openclash
endef

define Build/Prepare
	mkdir -p $(PKG_BUILD_DIR)
	gzip -dc $(DL_DIR)/$(PKG_SOURCE) > $(PKG_BUILD_DIR)/clash_meta
endef

define Build/Compile
endef

define Package/tr3600-mihomo/install
	$(INSTALL_DIR) $(1)/etc/openclash/core
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/clash_meta $(1)/etc/openclash/core/clash_meta
endef

$(eval $(call BuildPackage,tr3600-mihomo))
